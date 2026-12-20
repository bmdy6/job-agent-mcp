"""One private BOSS digest per local day, only from fresh list evidence."""
from datetime import datetime
import re
import time
from zoneinfo import ZoneInfo

from job_agent import notify
from job_agent.notification_topics import allowed
from job_agent.store.notifications import notification_sender

LABELS = {'interview': '面试', 'question': '提问', 'resume_request': '简历'}
CLOSED = re.compile('很遗憾|暂无合适|不合适|不匹配|未能通过|简历收到|简历已收到|收到.{0,3}简历|暂不考虑|不符合|已入库')


def concise(topics):
    """The two-topic Telegram preset is for actionable replies and account blocks."""
    return set(topics) == {'reply', 'user_action'}


def actionable(category, body):
    text = body or ''
    if category not in LABELS:
        return False
    if re.search('面试|面谈|约个时间', text) and re.search('方便|可以|请确认|邀请您|几点', text):
        return True
    return not CLOSED.search(text)


def current_messages(rows):
    """Only the inbound turn after the last outgoing message can require action."""
    latest = {}
    for row in rows:
        platform = row.get('platform')
        mid = row['message_id']
        thread = (platform, mid.split(':', 1)[0] if platform == 'boss' and ':' in mid else row['job_id'])
        try:
            stamp = datetime.fromisoformat(row['occurred_at'].replace('Z', '+00:00'))
            if not stamp.tzinfo:
                continue
        except (AttributeError, ValueError):
            continue
        key = stamp, row['direction'] == 'outbound', row.get('id', 0)
        if thread not in latest or key > latest[thread][0]:
            latest[thread] = key, (platform, mid)
    return {identity for (_, outgoing, _), identity in latest.values() if not outgoing}


def candidates(rows, live, now):
    latest = {}
    for row in rows:
        if row.get('platform') != 'boss':
            continue
        cid, sep, mid = row['message_id'].partition(':')
        if not sep or cid not in live:
            continue
        try:
            stamp = datetime.fromisoformat(row['occurred_at'].replace('Z', '+00:00'))
            if not stamp.tzinfo:
                continue
            stamp = stamp.astimezone(now.tzinfo)
        except (ValueError, AttributeError, OverflowError):
            continue
        key = stamp, row['direction'] == 'outbound', mid == live[cid]
        if cid not in latest or key > latest[cid][0]:
            latest[cid] = key, row
    for (stamp, outgoing, matches), row in latest.values():
        if outgoing or not matches or stamp.date() >= now.date():
            continue
        if actionable(row.get('classification'), row['body']):
            yield stamp, row


def remind(store, config, cursor):
    if not config.notify.enabled:
        return 0, 0
    now = datetime.now(ZoneInfo(config.engine.timezone))
    options = config.engine.monitor.for_platform('boss')
    jobs = {j['id']: j for j in store.list_monitor_jobs()}
    lines = []
    known_lines = []
    for stamp, row in candidates(store.list_replies(), cursor.live_inbound, now):
        job = jobs.get(row['job_id'])
        category = row['classification']
        if not job or not options.notify.allows(category):
            continue
        label = LABELS[category]
        lines.append((category != 'interview', -stamp.timestamp(),
                      f"{stamp:%m-%d %H:%M} {label} · {job['company'][:22]}"))
        if row['message_id'].partition(':')[0] in getattr(cursor, 'known_inbound', cursor.live_inbound):
            known_lines.append(lines[-1])
    if not lines:
        return 0, 0
    sent = failed = 0
    with notification_sender(time.monotonic()+50, store):
        for name, channel in config.notify.channels.items():
            if not channel.enabled or not allowed(config.notify, channel, 'reply'):
                continue
            selected = lines if channel.type == 'telegram' and concise(config.notify.telegram_topics) else known_lines
            if not selected:
                continue
            title = f'BOSS 待回复 · {len(selected)} 条'
            body = '\n'.join(line for _, _, line in sorted(selected)[:8])
            if len(selected) > 8:
                body += f'\n另有 {len(selected)-8} 条，请查看聊天列表'
            key = f'boss-overdue:{now.date()}:{name}'
            if store.notification_sent(key):
                continue
            with store.transaction():
                ident = store.enqueue_notification(key, name, title, body, kind='boss_overdue', topic='reply')
                store.refresh_notification(key, title, body)
            result = notify.send_one(channel, title, body, durable=False, topic='reply',
                                     notify_settings=config.notify)
            store.notification_result(ident, result['success'], result.get('error_code', ''))
            if result['success']:
                sent += 1
            else:
                failed += 1
    return sent, failed
