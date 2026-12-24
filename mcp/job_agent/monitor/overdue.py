"""One private BOSS digest per local day, only from fresh list evidence."""
from datetime import datetime
import re
import time
from zoneinfo import ZoneInfo

from job_agent import notify
from job_agent.notification_topics import allowed
from job_agent.platforms.spec import is_trusted_chat_url
from job_agent.service.reply_classification import effective_category
from job_agent.store.notifications import notification_sender

LABELS = {'interview': '面试', 'question': '提问', 'resume_request': '简历'}
CLOSED = re.compile(
    '很遗憾|暂无合适|不合适|不(?:太|很|完全|够)?匹配|未能通过|简历收到|简历已收到|收到.{0,3}简历|暂不考虑|不符合|已入库'
    '|(?:职位|岗位)(?:已)?关闭'
    '|初筛通过后.{0,12}(?:电话|联系|邀约|沟通)'
    '|(?:先|将做|会做)?(?:初步)?评估.{0,12}(?:简历|后)?[^。！!]*?(?:合适|若合适).{0,18}(?:联系|通知)'
)
OVERDUE_MAX_AGE_DAYS = 7
INTERVIEW_OVERDUE_MAX_AGE_DAYS = 14


def engaged_job_ids(store, replies):
    """Jobs the user applied to or already replied to."""
    from job_agent.store.monitoring import eligible_job_ids
    engaged = eligible_job_ids(store.list_deliveries())
    engaged.update(row['job_id'] for row in replies if row.get('direction') == 'outbound')
    return engaged


def relevant_job(job, config, *, engaged=False):
    """Suppress cold-inbound recruiter spam that violates configured job filters."""
    if engaged:
        return True
    filters = getattr(getattr(config, 'collect', None), 'filters', None)
    if filters is None:
        return True
    from job_agent.domain.eligibility import eligibility_reasons
    from job_agent.domain.fit import city_block
    from job_agent.domain.job_facts import compact
    if eligibility_reasons(
        job,
        salary_min_k=None,
        title_include=filters.title_include,
        title_exclude=filters.title_exclude,
        company_exclude=filters.company_exclude,
        blocked_companies=filters.blocked_companies,
    ):
        return False
    policy = getattr(filters, 'fit', None)
    if policy is not None:
        company = job.get('company') or ''
        title = job.get('title') or ''
        jd = job.get('jd') or ''
        city = job.get('city') or ''
        if any(compact(t) and compact(t) in compact(company) for t in policy.excluded_employers):
            return False
        text = compact(title + ' ' + jd)
        if any(compact(t) and compact(t) in text for t in policy.excluded_terms):
            return False
        if city.strip() and policy.allowed_cities and city_block(city, '', '', policy.allowed_cities):
            return False
    return True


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
        if row.get('id_origin') not in (None, '', 'platform') or row.get('is_excerpt'):
            continue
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
        category = effective_category(row)
        if actionable(category, row['body']):
            yield stamp, {**row, 'classification': category}


def digest_text(rows):
    """Bind each displayed row to its own validated BOSS conversation."""
    lines, links = [], {}
    for index, (_, _, label, url) in enumerate(sorted(rows)[:30], 1):
        line = f"{index}. {' '.join(label.split())}"
        lines.append(line)
        if is_trusted_chat_url('boss', url or '') and re.fullmatch(
            r'https://www[.]zhipin[.]com/web/geek/chat[?]id=[A-Za-z0-9_~-]{1,160}&source=0',
            url or '',
        ):
            links[line] = url
    if len(rows) > 30:
        lines.append(f'另有 {len(rows)-30} 条，查看聊天列表')
        links[lines[-1]] = 'https://www.zhipin.com/web/geek/chat'
    return '\n'.join(lines), links


def remind(store, config, cursor):
    if not config.notify.enabled:
        return 0, 0
    now = datetime.now(ZoneInfo(config.engine.timezone))
    options = config.engine.monitor.for_platform('boss')
    jobs = {j['id']: j for j in store.list_monitor_jobs()}
    replies = store.list_replies()
    engaged = engaged_job_ids(store, replies)
    fresh_lines = []
    known_lines = []
    for stamp, row in candidates(replies, cursor.live_inbound, now):
        job = jobs.get(row['job_id'])
        category = row['classification']
        if not job or not options.notify.allows(category):
            continue
        if not relevant_job(job, config, engaged=job['id'] in engaged):
            continue
        label = LABELS[category]
        title_part = f" · {job['title'][:18]}" if (job.get('title') or '').strip() else ''
        entry = (category != 'interview', -stamp.timestamp(),
                 f"{stamp:%m-%d %H:%M} {label} · {job['company'][:18]}{title_part}", row.get('chat_url') or '')
        max_age = INTERVIEW_OVERDUE_MAX_AGE_DAYS if category == 'interview' else OVERDUE_MAX_AGE_DAYS
        if (now.date() - stamp.date()).days <= max_age:
            fresh_lines.append(entry)
        if row['message_id'].partition(':')[0] in getattr(cursor, 'known_inbound', cursor.live_inbound):
            known_lines.append(entry)
    if not fresh_lines and not known_lines:
        return 0, 0
    sent = failed = 0
    with notification_sender(time.monotonic()+50, store):
        for name, channel in config.notify.channels.items():
            if not channel.enabled or not allowed(config.notify, channel, 'reply'):
                continue
            selected = fresh_lines if channel.type == 'telegram' and concise(config.notify.telegram_topics) else known_lines
            if not selected:
                continue
            title = f'BOSS 待回复 · {len(selected)} 条'
            body, links = digest_text(selected)
            link_options = {'telegram_links': links} if channel.type == 'telegram' and links else {}
            key = f'boss-overdue:{now.date()}:{name}'
            if store.notification_sent(key):
                continue
            with store.transaction():
                ident = store.enqueue_notification(key, name, title, body, kind='boss_overdue', topic='reply')
                store.refresh_notification(key, title, body)
            result = notify.send_one(channel, title, body, durable=False, topic='reply',
                                     notify_settings=config.notify, **link_options)
            store.notification_result(ident, result['success'], result.get('error_code', ''))
            if result['success']:
                sent += 1
            else:
                failed += 1
    return sent, failed
