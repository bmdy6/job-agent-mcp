"""One private BOSS digest per local day, only from fresh list evidence."""
from datetime import datetime
import re
import time
from zoneinfo import ZoneInfo

from job_agent import notify
from job_agent.notification_topics import allowed
from job_agent.store.notifications import notification_sender

LABELS = {'interview': '面试', 'question': '提问', 'resume_request': '简历'}
CLOSED = re.compile('很遗憾|暂无合适|不合适|不匹配|未能通过|简历收到|简历已收到|收到.{0,3}简历|暂不|不符合|已入库')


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
        if row.get('classification') in LABELS and not CLOSED.search(row['body'] or ''):
            yield stamp, row


def remind(store, config, cursor):
    if not config.notify.enabled:
        return 0, 0
    now = datetime.now(ZoneInfo(config.engine.timezone))
    options = config.engine.monitor.for_platform('boss')
    jobs = {j['id']: j for j in store.list_monitor_jobs()}
    lines = []
    for stamp, row in candidates(store.list_replies(), cursor.live_inbound, now):
        job = jobs.get(row['job_id'])
        category = row['classification']
        if not job or not options.notify.allows(category):
            continue
        label = LABELS[category]
        lines.append((category != 'interview', -stamp.timestamp(),
                      f"{stamp:%m-%d %H:%M} {label} · {job['company'][:22]}"))
    if not lines:
        return 0, 0
    title = f'BOSS 跨天待核对 · {len(lines)} 个会话'
    body = '\n'.join(line for _, _, line in sorted(lines)[:40])
    if len(lines) > 40:
        body += f'\n另有 {len(lines)-40} 条，请查看聊天列表'
    sent = failed = 0
    with notification_sender(time.monotonic()+50, store):
        for name, channel in config.notify.channels.items():
            if not channel.enabled or not allowed(config.notify, channel, 'reply'):
                continue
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
