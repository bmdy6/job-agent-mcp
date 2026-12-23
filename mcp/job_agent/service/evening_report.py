"""Scheduled once-daily evening summary for Telegram (default 21:00 local time).

Summarizes per-platform confirmed deliveries, greetings, relevant HR replies,
interviews, and the concrete list of companies/roles applied to today.
"""
from datetime import datetime
import logging
import time
from zoneinfo import ZoneInfo

from job_agent import notify
from job_agent.engine.cooldown import CONFIRMED_APPLICATION_REASONS
from job_agent.monitor.overdue import (
    INTERVIEW_OVERDUE_MAX_AGE_DAYS,
    actionable,
    current_messages,
    engaged_job_ids,
    relevant_job,
)
from job_agent.platforms.spec import PLATFORM_LABELS, PLATFORMS, is_trusted_chat_url
from job_agent.service.reply_classification import effective_category
from job_agent.store.notifications import notification_sender
from job_agent.textfmt import table

log = logging.getLogger(__name__)


def _local_dt(value, zone):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=zone)
    return stamp.astimezone(zone)


def collect_daily_snapshot(store, config, *, now=None):
    """Build today's deduplicated job-search summary in engine.timezone."""
    ts = time.time() if now is None else now
    zone = ZoneInfo(config.engine.timezone)
    local_now = datetime.fromtimestamp(ts, zone)
    today = local_now.date()

    enabled_platforms = [
        p for p in PLATFORMS
        if config.engine.platforms[p].enabled or config.engine.monitor.enabled(p)
    ]
    if not enabled_platforms:
        enabled_platforms = list(PLATFORMS)

    per_platform = {
        p: {'sent': 0, 'greetings': 0, 'greeting_unknown': 0, 'replies': 0, 'interviews': 0}
        for p in enabled_platforms
    }

    rows = store.connection.execute(
        """SELECT d.id, d.job_id, d.status, d.reason_code, d.greeting, d.kind, d.created_at,
                  j.platform, j.company, j.title, j.city, j.salary
           FROM deliveries d
           JOIN jobs j ON j.id = d.job_id
           ORDER BY d.id ASC"""
    ).fetchall()

    applied_jobs = {}
    unverified_ids = set()
    skipped_ids = set()
    failed_ids = set()

    for r in rows:
        if r['kind'] in {'reconcile', 'followup'} or str(r['kind'] or '').startswith('legacy_'):
            continue
        stamp = _local_dt(r['created_at'], zone)
        if not stamp or stamp.date() != today:
            continue
        jid = r['job_id']
        status = r['status']
        reason = r['reason_code'] or ''
        is_confirmed = status == 'sent' or reason in CONFIRMED_APPLICATION_REASONS
        if is_confirmed:
            unverified_ids.discard(jid)
            has_greeting = bool((r['greeting'] or '').strip())
            greeting_confirmed = has_greeting and reason != 'application_confirmed_greeting_unknown'
            greeting_unknown = has_greeting and reason == 'application_confirmed_greeting_unknown'
            existing = applied_jobs.get(jid)
            if existing is None:
                applied_jobs[jid] = {
                    'job_id': jid,
                    'time': stamp.strftime('%H:%M'),
                    'platform': r['platform'],
                    'company': (r['company'] or '').strip(),
                    'title': (r['title'] or '').strip(),
                    'city': (r['city'] or '').strip(),
                    'salary': (r['salary'] or '').strip(),
                    'greeting_confirmed': greeting_confirmed,
                    'greeting_unknown': greeting_unknown,
                    'reason_code': reason,
                }
            else:
                if greeting_confirmed:
                    existing['greeting_confirmed'] = True
                    existing['greeting_unknown'] = False
        elif status == 'unverified':
            if jid not in applied_jobs:
                unverified_ids.add(jid)
        elif status == 'skipped':
            if reason in {'not_started', 'agency_identity_unverified'}:
                unverified_ids.discard(jid)
            if jid not in applied_jobs:
                skipped_ids.add(jid)
        elif status == 'failed':
            if jid not in applied_jobs:
                failed_ids.add(jid)

    applied_list = list(applied_jobs.values())
    for item in applied_list:
        bucket = per_platform.setdefault(
            item['platform'],
            {'sent': 0, 'greetings': 0, 'greeting_unknown': 0, 'replies': 0, 'interviews': 0},
        )
        bucket['sent'] += 1
        if item['greeting_confirmed']:
            bucket['greetings'] += 1
        elif item['greeting_unknown']:
            bucket['greeting_unknown'] += 1

    all_replies = store.list_replies()
    engaged = engaged_job_ids(store, all_replies)
    jobs_by_id = {j['id']: j for j in store.list_jobs(include_deleted=True)}
    reply_items = []
    seen_reply_jobs = set()
    interview_jobs = set()

    for reply in all_replies:
        if reply.get('direction') != 'inbound':
            continue
        if reply.get('id_origin') not in (None, '', 'platform') or reply.get('is_excerpt'):
            continue
        stamp = _local_dt(reply.get('occurred_at'), zone)
        if not stamp or stamp.date() != today:
            continue
        job = jobs_by_id.get(reply['job_id'])
        if not job:
            continue
        if not relevant_job(job, config, engaged=job['id'] in engaged):
            continue
        category = effective_category(reply) or 'other'
        if category == 'rejection':
            continue
        platform = job['platform']
        bucket = per_platform.setdefault(
            platform,
            {'sent': 0, 'greetings': 0, 'greeting_unknown': 0, 'replies': 0, 'interviews': 0},
        )
        if (platform, job['id']) not in seen_reply_jobs:
            seen_reply_jobs.add((platform, job['id']))
            bucket['replies'] += 1
            reply_items.append({
                'time': stamp.strftime('%H:%M'),
                'platform': platform,
                'company': (job.get('company') or '').strip(),
                'title': (job.get('title') or '').strip(),
                'category': category,
            })
        if category == 'interview' and (platform, job['id']) not in interview_jobs:
            interview_jobs.add((platform, job['id']))
            bucket['interviews'] += 1

    unreplied_days = config.notify.evening_report.unreplied_days
    pending_ids = current_messages(all_replies)
    priority_order = {'interview': 0, 'resume_request': 1, 'question': 2}
    unreplied_candidates = []
    for reply in all_replies:
        if reply.get('direction') != 'inbound':
            continue
        if (reply.get('platform'), reply.get('message_id')) not in pending_ids:
            continue
        stamp = _local_dt(reply.get('occurred_at'), zone)
        if not stamp:
            continue
        age_days = (today - stamp.date()).days
        if age_days < 0:
            continue
        job = jobs_by_id.get(reply['job_id'])
        if not job:
            continue
        if not relevant_job(job, config, engaged=job['id'] in engaged):
            continue
        category = effective_category(reply) or 'other'
        body_text = reply.get('body') or ''
        if not actionable(category, body_text):
            continue
        max_age = max(unreplied_days, INTERVIEW_OVERDUE_MAX_AGE_DAYS) if category == 'interview' else unreplied_days
        if age_days > max_age:
            continue
        compact_body = ' '.join(body_text.split())
        snippet = (compact_body[:96] + '…') if len(compact_body) > 97 else compact_body
        raw_url = (reply.get('chat_url') or '').strip()
        platform = job['platform']
        chat_url = raw_url if is_trusted_chat_url(platform, raw_url) else ''
        unreplied_candidates.append((
            priority_order.get(category, 3),
            -stamp.timestamp(),
            {
                'job_id': job['id'],
                'reply_id': reply.get('id'),
                'time': stamp.strftime('%m-%d %H:%M'),
                'age_days': age_days,
                'platform': platform,
                'company': (job.get('company') or '').strip(),
                'title': (job.get('title') or '').strip(),
                'category': category,
                'snippet': snippet,
                'chat_url': chat_url,
            },
        ))
    unreplied_candidates.sort(key=lambda item: (item[0], item[1]))
    unreplied_items = [item[2] for item in unreplied_candidates]

    return {
        'date': today.isoformat(),
        'timezone': config.engine.timezone,
        'weekday': local_now.weekday(),
        'unreplied_days': unreplied_days,
        'platforms': per_platform,
        'applied': applied_list,
        'replies': reply_items,
        'unreplied': unreplied_items,
        'totals': {
            'sent': len(applied_list),
            'greetings': sum(v['greetings'] for v in per_platform.values()),
            'greeting_unknown': sum(v['greeting_unknown'] for v in per_platform.values()),
            'replies': sum(v['replies'] for v in per_platform.values()),
            'interviews': sum(v['interviews'] for v in per_platform.values()),
            'unreplied': len(unreplied_items),
            'unverified': len(unverified_ids),
            'skipped': len(skipped_ids),
            'failed': len(failed_ids),
        },
    }


def render_evening_report_with_links(snapshot, config):
    """Render concise mobile-friendly Telegram evening summary plus trusted chat links."""
    totals = snapshot['totals']
    title = f"📊 今日求职汇总 · {snapshot['date']}"
    lines = []
    links = {}

    greeting_text = f"打招呼 {totals['greetings']} 个"
    if totals['greeting_unknown']:
        greeting_text += f"（另 {totals['greeting_unknown']} 个招呼回执待确认）"
    summary_parts = [
        f"投递 {totals['sent']} 家",
        greeting_text,
        f"有效回复 {totals['replies']} 家",
        f"面试 {totals['interviews']} 个",
    ]
    if totals.get('unreplied'):
        summary_parts.append(f"待回复 {totals['unreplied']} 条")
    lines.append('总计：' + '｜'.join(summary_parts))
    extra_notes = []
    if totals['unverified']:
        extra_notes.append(f"未确认 {totals['unverified']}")
    if totals['skipped']:
        extra_notes.append(f"跳过 {totals['skipped']}")
    if totals['failed']:
        extra_notes.append(f"失败 {totals['failed']}")
    if extra_notes:
        lines.append('其他状态：' + '｜'.join(extra_notes))

    table_rows = []
    for platform, stats in snapshot['platforms'].items():
        greet_cell = str(stats['greetings'])
        if stats['greeting_unknown']:
            greet_cell = f"{stats['greetings']}+{stats['greeting_unknown']}?"
        table_rows.append([
            PLATFORM_LABELS.get(platform, platform),
            str(stats['sent']),
            greet_cell,
            str(stats['replies']),
            str(stats['interviews']),
        ])
    lines.append('')
    lines.extend(table(['平台', '投递', '打招呼', '回复', '面试'], table_rows, numeric=(1, 2, 3, 4)))

    cat_labels = {'interview': '面试', 'resume_request': '要简历', 'question': '提问', 'other': '回复'}
    unreplied = snapshot.get('unreplied') or []
    unreplied_max = config.notify.evening_report.unreplied_max_items
    unreplied_days = snapshot.get('unreplied_days', config.notify.evening_report.unreplied_days)
    if unreplied:
        lines.append('')
        lines.append(f"⏰ 待回复 HR 消息（共 {len(unreplied)} 条，点击直达聊天）：")
        for idx, item in enumerate(unreplied[:unreplied_max], 1):
            plat = PLATFORM_LABELS.get(item['platform'], item['platform'])
            cat = cat_labels.get(item['category'], '回复')
            company = (item.get('company') or '未知公司')[:18]
            role = (item.get('title') or '').strip()[:18]
            role_part = f" · {role}" if role else ''
            header = f"{idx}. [{plat}/{cat}] {item['time']} · {company}{role_part}"
            lines.append(header)
            chat_url = item.get('chat_url') or ''
            if is_trusted_chat_url(item['platform'], chat_url):
                links[header] = chat_url
            snippet = (item.get('snippet') or '').strip()
            if snippet:
                lines.append(f"   「{snippet}」")
        if len(unreplied) > unreplied_max:
            lines.append(f"另有 {len(unreplied) - unreplied_max} 条待回复，请在本地查看。")

    applied = snapshot['applied']
    max_items = config.notify.evening_report.max_items
    lines.append('')
    if applied:
        lines.append(f"今日投递名单（共 {len(applied)} 家）：")
        for idx, item in enumerate(applied[:max_items], 1):
            plat = PLATFORM_LABELS.get(item['platform'], item['platform'])
            meta = ' · '.join(p for p in (item['salary'], item['city']) if p)
            suffix = f"（{meta}）" if meta else ''
            company = item['company'][:18] or '未知公司'
            role = item['title'][:20] or '未知岗位'
            lines.append(f"{idx}. [{plat}] {company} · {role}{suffix}")
        if len(applied) > max_items:
            lines.append(f"另有 {len(applied) - max_items} 家，请在本地查看。")
    else:
        if snapshot['weekday'] >= 5 and config.engine.weekend_daily_limit == 0:
            lines.append('今日投递名单：周末休投（已配置 weekend_daily_limit=0）。')
        else:
            lines.append('今日投递名单：暂无已确认投递。')

    replies = snapshot['replies']
    if replies:
        lines.append('')
        lines.append(f"今日有效 HR 回复（{len(replies)} 家）：")
        for idx, item in enumerate(replies[:10], 1):
            plat = PLATFORM_LABELS.get(item['platform'], item['platform'])
            cat = cat_labels.get(item['category'], '回复')
            lines.append(f"{idx}. [{plat}/{cat}] {item['company'][:18]} · {item['title'][:20]}")

    return title, '\n'.join(lines), links


def render_evening_report(snapshot, config):
    """Render concise mobile-friendly Telegram evening summary."""
    title, body, _ = render_evening_report_with_links(snapshot, config)
    return title, body


def send_evening_report(store, config, *, now=None, force=False, scheduled=False):
    """Send today's evening summary once per local day (or immediately when force=True)."""
    ts = time.time() if now is None else now
    settings = config.notify.evening_report
    if not config.notify.enabled:
        return {'sent': 0, 'failed': 0, 'skipped': 0, 'reason': 'notify_disabled'}
    if scheduled:
        if not settings.enabled:
            return {'sent': 0, 'failed': 0, 'skipped': 0, 'reason': 'disabled'}
        zone = ZoneInfo(config.engine.timezone)
        local_now = datetime.fromtimestamp(ts, zone)
        if (local_now.hour, local_now.minute) < (settings.hour, settings.minute):
            return {'sent': 0, 'failed': 0, 'skipped': 0, 'reason': 'before_time'}

    snapshot = collect_daily_snapshot(store, config, now=ts)
    title, body, links = render_evening_report_with_links(snapshot, config)
    sent = failed = skipped = 0
    with notification_sender(time.monotonic() + 50, store):
        for name, channel in config.notify.channels.items():
            if not channel.enabled:
                continue
            key = (
                f"evening-report:{snapshot['date']}:{name}:manual:{int(ts)}"
                if force else f"evening-report:{snapshot['date']}:{name}"
            )
            if not force and store.notification_sent(key):
                skipped += 1
                continue
            with store.transaction():
                ident = store.enqueue_notification(key, name, title, body, kind='evening_report', topic='delivery_summary')
                store.refresh_notification(key, title, body)
            link_options = {'telegram_links': links} if channel.type == 'telegram' and links else {}
            result = notify.send_one(channel, title, body, durable=False, topic='delivery_summary', **link_options)
            store.notification_result(ident, result['success'], result.get('error_code', ''))
            if result['success']:
                sent += 1
            else:
                failed += 1
    return {'sent': sent, 'failed': failed, 'skipped': skipped, 'title': title, 'body': body, 'links': links}
