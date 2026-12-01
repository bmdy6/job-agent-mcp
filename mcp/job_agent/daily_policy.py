"""Pure daily decisions. Inputs are snapshots; no clock, store or effects here."""
from collections import Counter
from job_agent.engine.job_ranking import eligible_activity, rank_jobs
from job_agent.runtime_policy import NON_BLOCKING_COLLECTION_ERRORS

BUSY_COLLECTION_ERRORS = frozenset({'platform_busy'})


def select_candidates(eligible, settings, *, cutoff, remaining, blocked, scores):
    remaining = dict(remaining)
    old = [j for j in eligible if j['id'] <= cutoff and eligible_activity(j, settings)]
    new = [j for j in eligible if j['id'] > cutoff and eligible_activity(j, settings)]
    counts = dict(Counter(j['platform'] for j in old + new))
    chosen = []
    for group in (rank_jobs(old, settings, scores), rank_jobs(new, settings, scores)):
        for job in group:
            p = job['platform']
            if p not in blocked and (remaining[p] is None or remaining[p] > 0):
                chosen.append(job)
                if remaining[p] is not None:
                    remaining[p] -= 1
        if any(j not in chosen for j in old):
            break
    return chosen, counts


def batch_groups(selected, settings, *, blocked, consumed, cap=None):
    consumed = Counter(consumed)
    groups = {}
    for job in selected:
        p = job['platform']
        if p in blocked or (cap is not None and consumed[p] >= cap):
            continue
        consumed[p] += 1
        groups.setdefault(settings.platforms[p].attachment_name, []).append(job['id'])
    return list(groups.values()), consumed


def collection_complete(collection):
    return not (collection.get('busy') or collection.get('stopped') or any(
        s.get('budget_exhausted') or s.get('lists_deferred') or
        (s.get('error') and s['error'] not in NON_BLOCKING_COLLECTION_ERRORS)
        for s in collection.get('platforms', {}).values()))


def delivery_blocks(config, collection, paused, unverified, now):
    from job_agent.engine.models import PLATFORMS
    from job_agent.engine.resume_contract import resume_block_reason
    blocked = {p for p,s in collection.get('platforms', {}).items()
               if s.get('error') and s['error'] not in NON_BLOCKING_COLLECTION_ERRORS} | set(paused)
    resume = {p:reason.value for p,cfg in config.engine.platforms.items() if cfg.enabled
              and (reason := resume_block_reason(p, cfg))}
    blocked.update(resume)
    if collection.get('busy') or collection.get('stopped'):
        blocked = set(PLATFORMS)
    cooling = {}
    for p,(count,latest) in (unverified.items() if config.engine.stop_on_unverified else ()):
        if p in blocked:
            continue
        if count >= config.daily.unverified_daily_stop:
            cooling[p] = 'unverified_daily_stop'
        elif latest and now - latest < config.daily.unverified_cooldown_minutes * 60:
            cooling[p] = 'unverified_cooldown'
    return blocked | cooling.keys(), resume, cooling


def finish(report, config, *, retry_pending, cooling):
    collection = report['collection']
    rows = list(collection.get('platforms', {}).values())
    errors = [s['error'] for s in rows if s.get('error')
              and s['error'] not in NON_BLOCKING_COLLECTION_ERRORS | BUSY_COLLECTION_ERRORS
              and s['error'] not in {'risk_control','risk_control_paused','login_required','login_paused'}]
    if collection.get('busy') or collection.get('stopped'):
        errors.append('collection_busy_or_stopped')
    pending = config.daily.collect_enabled and any(s.get('budget_exhausted') or s.get('lists_deferred') for s in rows)
    retry_pending = (retry_pending or pending or any(s.get('error') in BUSY_COLLECTION_ERRORS for s in rows)
                     or (config.daily.deliver_enabled and 'unverified_cooldown' in cooling.values()))
    reason = (errors[0] if errors else 'collection_pending' if pending else 'delivery_pending' if retry_pending
              else report['errors'][0]['error'] if report.get('errors') else 'ok')
    return ('failed' if report.get('errors') or errors else 'deferred' if retry_pending else 'completed'), reason
