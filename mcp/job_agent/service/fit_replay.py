"""Offline eligibility comparison. Never sets up a browser, model or delivery queue."""
import json
from collections import Counter
from job_agent.analytics import stages
from job_agent.applications import SENT
from job_agent.domain.fit import FitPolicy, check_fit, screen
from job_agent.domain.job_facts import extract_facts
from job_agent.engine.cooldown import CONFIRMED_APPLICATION_REASONS
from job_agent.engine.tiering import evaluate
from job_agent.service.read_tools import events_from
from job_agent.store.scoring import scores
from job_agent.store.readonly import snapshot


def compare(store, config, policy):
    native = scores(store)
    current = config.engine
    proposed = current.model_copy(update={'fit': policy})
    for job in store.list_jobs():
        platform = current.platforms.get(job['platform'])
        disabled = 'disabled' if not platform or not platform.enabled else None
        before = disabled or screen(job, current)
        after = disabled or screen(job, proposed)
        score = native.get(job['id'], {}).get('score')
        source = 'native'
        if score is None:
            score = job.get('legacy_score') or None
            source = 'legacy' if score is not None else 'missing'
        tier = evaluate(job, config.tiering, base_score=score)
        yield dict(id=job['id'], before=before, after=after, source=source,
                   match_score=score, tier_score=tier['tier_score'], breakdown=tier['score_breakdown'])


def application_hold_ids(store, *, manual=False, job_id=None):
    """Jobs with confirmed application evidence or an unresolved delivery."""
    # A scheduler deferral before any attempt is safe to show to the owner.
    # Unknown pending reasons, uncertain effects and application evidence still win.
    deferred = {'daily_limit', 'hourly_limit', 'platform_busy', 'outside_hours'} if manual else set()
    excluded = {str(row['job_id']) for row in store.list_deliveries(job_id)
                if row['status'] in {'sent', 'unverified'}
                or (row['status'] == 'pending' and row['reason_code'] not in deferred)
                or row['reason_code'] in (*CONFIRMED_APPLICATION_REASONS, 'already_applied')}
    return excluded | {str(event['job_id']) for event in events_from(store) if 'applied' in stages([event['event']])}


def review_candidates(store, config, *, policy=None, limit=50):
    """Return jobs that would pass the static screen after one review blocker clears."""
    if limit <= 0:
        return []
    settings = config.engine if policy is None else config.engine.model_copy(update={'fit': policy})
    if settings.fit is None:
        return []
    without_weekends = settings.model_copy(update={
        'fit': settings.fit.model_copy(update={'require_weekends': False}),
    })
    excluded = application_hold_ids(store)
    native = scores(store)
    candidates = []
    for job in store.list_jobs():
        if str(job['id']) in excluded or job.get('legacy_status') in SENT:
            continue
        reason = screen(job, settings)
        if reason == 'unknown_weekends':
            if screen(job, without_weekends):
                continue
        elif reason != 'review_role' or check_fit(job, settings.fit):
            continue
        facts = extract_facts(job)
        tier = evaluate(job, config.tiering, base_score=native.get(job['id'], {}).get('score'))
        candidates.append(dict(job, reason=reason, work_district=facts.work_district,
                               weekend_status=facts.weekend_status, salary_band=facts.salary_band,
                               tier_score=tier['tier_score']))
    candidates.sort(key=lambda job: (job['tier_score'], job['collected_at']), reverse=True)
    return candidates[:limit]


if __name__ == '__main__':
    import sys
    from job_agent.config import load_config
    policy = FitPolicy.model_validate_json(sys.stdin.read())
    with snapshot() as store:
        rows = list(compare(store, load_config(), policy))
    print(json.dumps({'before': Counter(r['before'] or 'pass' for r in rows),
                      'after': Counter(r['after'] or 'pass' for r in rows),
                      'rows': rows}, ensure_ascii=False))
