"""Scheduled Telegram shortlists for manual applications."""
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from job_agent.applications import SENT
from job_agent.domain.fit import screen
from job_agent.domain.job_facts import extract_facts
from job_agent.engine.tiering import evaluate
from job_agent.notification_topics import allowed
from job_agent.platforms.greeting import utf16_length
from job_agent.platforms.salutation import prefix
from job_agent.platforms.spec import PLATFORM_LABELS
from job_agent.service.fit_replay import application_hold_ids, review_candidates
from job_agent.store.scoring import scores
from job_agent.textfmt import clip

TOPIC = 's_tier_digest'
JOB_KEY = TOPIC + ':job:'
REVIEW_NOTES = {'unknown_weekends': '待确认双休', 'review_role': '待核对岗位职责'}


def select_digest_candidates(store, config, *, limit=None):
    settings = config.notify.s_tier_digest
    limit = settings.max_items if limit is None else limit
    if limit <= 0:
        return []
    jobs = store.list_jobs()
    pushed = {row[0] for row in store.connection.execute(
        "SELECT job_id FROM source_history WHERE source_key GLOB ?", (JOB_KEY + '*',))}
    held = application_hold_ids(store)
    native = scores(store)
    candidates = []
    for job in jobs:
        ident = job['id']
        if ident in pushed or str(ident) in held or job.get('legacy_status') in SENT or screen(job, config.engine):
            continue
        tier = evaluate(job, config.tiering, base_score=native.get(ident, {}).get('score'))
        if tier['tier'] == 'S' or tier['tier_score'] >= settings.min_tier_score:
            candidates.append(dict(job, tier=tier['tier'], tier_score=tier['tier_score']))
    if settings.include_review_candidates:
        # Filter prior sends before applying the final cap across both sources.
        candidates.extend(job for job in review_candidates(store, config, limit=len(jobs))
                          if job['id'] not in pushed and job['tier_score'] >= settings.min_tier_score)
    return sorted(candidates, key=lambda job: (job['tier_score'], job['collected_at']), reverse=True)[:limit]


def _local_time(config, now):
    zone = ZoneInfo(config.engine.timezone)
    if now is None:
        return datetime.now(zone)
    return now.astimezone(zone) if now.tzinfo is not None else now.replace(tzinfo=zone)


def _job_link(url):
    if not url or utf16_length(url) > 2000 or any(char.isspace() for char in url):
        return ''
    try:
        parts = urlsplit(url)
        if parts.scheme in {'http', 'https'} and parts.hostname and parts.username is None:
            return url
    except ValueError:
        pass
    return ''


def render_digest(candidates, config, *, now=None) -> tuple[str, str]:
    stamp = _local_time(config, now)
    title = f'⭐ 精选岗位汇总（{stamp:%m-%d %H:%M} · {len(candidates)} 个）'
    cards = []
    for job in candidates:
        facts = extract_facts(job)
        company = clip(job.get('company'), 26) or '公司未提供'
        role = clip(job.get('title'), 34) or '岗位未提供'
        salary = clip(job.get('salary'), 18) or '薪资待确认'
        area = clip(facts.work_district or job.get('city'), 16) or '地点待确认'
        weekend = {'yes': '双休', 'no': facts.weekend_evidence or '非双休', 'unknown': '双休待确认'}[facts.weekend_status]
        platform = PLATFORM_LABELS.get(job['platform'], job['platform'])
        reason = REVIEW_NOTES.get(job.get('reason'), 'S 级匹配' if job.get('tier') == 'S' else '筛选通过')
        link = _job_link(job.get('url')) or '链接未提供'
        opener = prefix('我对这个岗位感兴趣，方便聊聊吗？', job, config.greetings.salutation)
        cards.append(f'{company} | {role}\n{salary} · {area} · {weekend} · {platform}\n'
                     f"{reason} · {job['tier_score']:g} 分 · {link}\n{' '.join(opener.split())}")
    return title, '\n\n'.join(cards)


def _digest_parts(body):
    """Keep cards together and leave room for Telegram's title and run ID."""
    parts = []
    current = ''
    for card in body.split('\n\n'):
        joined = current + '\n\n' + card if current else card
        if current and utf16_length(joined) > 4000:
            parts.append(current)
            current = card
        else:
            current = joined
    return [*parts, current]


def run_scheduled_digest(store, config, *, now=None, dry_run=False):
    """Reserve a nonempty slot and its jobs when the outbox intents commit."""
    from job_agent.service.deliver import drain_daily_notifications, notification_channels

    stamp = _local_time(config, now)
    settings = config.notify.s_tier_digest
    if not settings.enabled or stamp.hour not in settings.hours:
        return None
    slot = f'{TOPIC}:slot:{stamp:%Y-%m-%d:%H}'
    seen = 'SELECT 1 FROM source_history WHERE source_key=?'
    if dry_run:
        if store.connection.execute(seen, (slot,)).fetchone():
            return None
        candidates = select_digest_candidates(store, config)
        return render_digest(candidates, config, now=stamp) if candidates else None

    channels = [key for key, channel in notification_channels(config).items()
                if channel.type == 'telegram' and allowed(config.notify, channel, TOPIC)]
    if not channels:
        return None
    rendered = None
    with store.transaction():
        if not store.connection.execute(seen, (slot,)).fetchone():
            candidates = select_digest_candidates(store, config)
            if not candidates:
                return None
            title, body = rendered = render_digest(candidates, config, now=stamp)
            for index, part in enumerate(_digest_parts(body)):
                for channel in channels:
                    store.enqueue_notification(f'daily:{slot}:{index}:{channel}', channel, title, part,
                                               kind='daily', topic=TOPIC)
            markers = [(slot, candidates[0]['id'])]
            markers.extend((JOB_KEY + str(job['id']), job['id']) for job in candidates)
            store.connection.executemany(
                'INSERT INTO source_history(source_key,job_id,action,occurred_at) VALUES(?,?,?,?)',
                [(key, job_id, TOPIC, stamp.isoformat()) for key, job_id in markers])
    drain_daily_notifications(store, config, run_id=slot)
    return rendered
