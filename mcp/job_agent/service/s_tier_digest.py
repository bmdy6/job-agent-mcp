"""Scheduled Telegram shortlists for manual applications."""
from datetime import datetime
import json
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
from job_agent.store.manual import CooldownView, owned_ids, stopped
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
    pushed.update(owned_ids(store))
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


def _telegram_channels(config):
    from job_agent.service.deliver import notification_channels
    return [key for key, channel in notification_channels(config).items()
            if channel.type == 'telegram' and allowed(config.notify, channel, TOPIC)]


def run_scheduled_digest(store, config, *, now=None, dry_run=False):
    """Reserve a nonempty slot and its jobs when the outbox intents commit."""
    from job_agent.service.deliver import drain_daily_notifications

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

    channels = _telegram_channels(config)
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


MANUAL = 'manual_application'
MANUAL_PREFIX = 'daily:' + MANUAL + ':'


def manual_pending(store, config, job, held):
    if not job or job['deleted_at'] or job['legacy_status'] in SENT or str(job['id']) in held:
        return False
    platform = config.engine.platforms.get(job['platform'])
    if not platform or not platform.enabled or not _job_link(job['url']) or screen(job, config.engine):
        return False
    from job_agent.engine.models import Job
    identity = Job(job['platform'], job['platform_job_id'], job['url'])
    return not stopped(store, job['id']) and not CooldownView(store).duplicate_for(
        identity, config.engine.cooldown)


def _manual_card(job, score, config, count):
    from job_agent.platforms.greeting import prepare_greeting
    platform = job['platform']
    options = config.engine.platforms[platform]
    # Local copy only, even when generation is enabled for automatic deliveries.
    base = options.greeting or config.engine.default_greeting or config.engine.short_greeting
    base = prepare_greeting(platform, base, options.greeting_newline_separator,
                            paragraph_separator=options.greeting_paragraph_separator,
                            greeting_mode=options.greeting_mode)
    greeting = prefix(base or '我对这个岗位感兴趣，方便聊聊吗？', job, config.greetings.salutation,
                      max_length=options.greeting_max_length)
    if utf16_length(greeting) > 1600:
        greeting = prefix('我对这个岗位感兴趣，方便聊聊吗？', job, config.greetings.salutation)
    label = PLATFORM_LABELS.get(platform, platform)
    title = ('待本人投递' if not count else f'本人投递提醒 {count}/3') + f" · #{job['id']}"
    body = (f"{label} · {clip(job['company'], 32) or '公司未提供'} | {clip(job['title'], 42) or '岗位未提供'}\n"
            f"{clip(job['salary'], 20) or '薪资待确认'} · {clip(job['city'], 32)} · {score:g} 分\n"
            f"{_job_link(job['url'])}\n\n```\n{greeting}\n```")
    return title, body


def _history(store, ident):
    return store.connection.execute(
        """SELECT status,error,sent_at,receipt FROM notifications
           WHERE dedupe_key GLOB ? ORDER BY id""", (f'{MANUAL_PREFIX}{ident}:*',)).fetchall()


def _attempts(history):
    # Reserve before transport. A timeout or crash may already have delivered the card.
    return sum(json.loads(row['receipt']).get('manual_attempts', 0) for row in history)


def _due(config, stamp):
    return any(stamp.strftime('%H:%M') >= t for t in config.ops.reply_times)


def pending_cards(store, config):
    held = application_hold_ids(store, manual=True)
    for ident, detail in store.connection.execute(
            "SELECT job_id,detail FROM source_history WHERE action='manual_application'"):
        job = store.get_job(ident)
        if manual_pending(store, config, job, held):
            yield job, json.loads(detail)['tier_score'], _history(store, ident)


def preview_pending(store, config):
    for job, score, history in pending_cards(store, config):
        title, body = _manual_card(job, score, config, 0)
        if any(r['status'] != 'sent' for r in history):
            title += ' · 待补发，请核对原通知渠道'
        yield title + '\n' + body


def run_manual_digest(store, config, *, now=None):
    """One frozen card per job and destination. Only real sends start the reminder clock."""
    from job_agent.service.deliver import drain_daily_notifications
    if not config.tiering.manual_application.enabled or not (channels := _telegram_channels(config)):
        return
    stamp = _local_time(config, now)
    # One owner, one card even if several Telegram channels are enabled.
    channel = channels[0]
    with store.transaction():
        for job, score, history in pending_cards(store, config):
            if any(r['status'] != 'sent' for r in history) or _attempts(history) >= 4:
                continue
            sent = [row for row in history if not row['error'] and row['sent_at']]
            if sent:
                last = datetime.fromisoformat(sent[-1]['sent_at'].replace('Z', '+00:00'))
                if not _due(config, stamp) or _local_time(config, last).date() >= stamp.date():
                    continue
            title, body = _manual_card(job, score, config, len(sent))
            key = f"{MANUAL_PREFIX}{job['id']}:{stamp.date()}:{channel}"
            store.enqueue_notification(key, channel, title, body, kind='daily', topic=TOPIC)
    drain_daily_notifications(store, config, run_id=MANUAL)


def claim_manual_send(store, config, entry):
    """Under the sender lock, recheck evidence and reserve the day before I/O."""
    from job_agent.store.database import now
    ident = int(entry['dedupe_key'][len(MANUAL_PREFIX):].split(':', 1)[0])
    held = application_hold_ids(store, manual=True, job_id=ident)
    if not manual_pending(store, config, store.get_job(ident), held):
        store.notification_result(entry['id'], True, 'manual_application_stopped')
        return False
    stamp = _local_time(config, datetime.fromisoformat(now()))
    history = _history(store, ident)
    if _attempts(history) >= 4:
        store.notification_result(entry['id'], True, 'manual_attempts_exhausted')
        return False
    if any(r['sent_at'] and not r['error'] for r in history) and not _due(config, stamp):
        return False
    today = stamp.date().isoformat()
    if any(json.loads(r['receipt']).get('manual_attempt_day', '') >= today for r in history):
        return False
    attempts = json.loads(entry['receipt']).get('manual_attempts', 0)
    store.notification_receipt(entry['id'], {'manual_attempt_day': today, 'manual_attempts': attempts + 1})
    return True
