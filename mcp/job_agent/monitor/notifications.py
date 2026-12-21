"""Persist per-channel, per-chunk receipts in the owned notification outbox."""
import json
import logging
import time
from zoneinfo import ZoneInfo
from functools import cache
from datetime import datetime
import job_agent.notify as notify
from job_agent.notification_topics import allowed, suppress
from job_agent.monitor.repository import sent_jobs
from job_agent.monitor.overdue import actionable, concise, current_messages, engaged_job_ids, relevant_job
from job_agent.monitor.receipts import digest
from job_agent.monitor.job_context import job_context_rows
from job_agent.monitor.notification_groups import prepare_group, GroupError

log = logging.getLogger(__name__)


def _merged_body(group, zone):
    """Fold whitespace-equivalent bodies for display; retain first text/time."""
    rows = {}
    for reply, _, stamp, _, _ in group:
        key = ' '.join(reply['body'].split())
        if key not in rows:
            rows[key] = [f"[{stamp.astimezone(zone):%H:%M}] {reply['body']}", 0]
        rows[key][1] += 1
    return '\n'.join(text + (f'（×{count}）' if count > 1 else '') for text, count in rows.values())


def poll_replies(store, config, *, wait_for_classification=False):
    result = {'sent': 0, 'failed': 0, 'skipped': 0, 'suppressed': 0}
    channels = {name: c for name, c in config.notify.channels.items() if c.enabled}
    if not config.notify.enabled or not channels:
        return result
    from job_agent.store.notifications import notification_sender
    policy = store.monitor_policy({'activated_at': time.time(),
        'backfill_hours': config.engine.monitor.backfill_hours,
        'cutoff': time.time()-config.engine.monitor.backfill_hours*3600})
    jobs = sent_jobs(store)
    from job_agent.store.signals import invitations
    invitation_rows = {i['reply_id']:i for i in invitations(store)}
    links = store.monitor_state().get('_links', {})
    seen = set()
    eligible_replies = []
    all_replies = store.list_replies()
    engaged = engaged_job_ids(store, all_replies)
    for reply in all_replies:
        job = jobs.get(reply['job_id'])
        if not job or reply['direction'] != 'inbound':
            continue
        options = config.engine.monitor.for_platform(job['platform'])
        if not config.engine.monitor.enabled(job['platform']):
            result['suppressed'] += 1
            continue
        if not relevant_job(job, config, engaged=job['id'] in engaged):
            result['suppressed'] += 1
            continue
        identity = (job['platform'], reply['message_id'])
        if identity in seen:
            continue
        seen.add(identity)
        try:
            stamp = datetime.fromisoformat(reply['occurred_at'].replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                raise ValueError('Unknown timezone')
            eligible = stamp.timestamp() >= policy['activated_at'] - options.backfill_hours * 3600
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            eligible = False
        if not eligible:
            result['suppressed'] += 1
            continue
        if wait_for_classification and config.engine.monitor.classification_enabled and reply.get('classification_source') in {'pending','processing'}:
            result['skipped'] += 1
            continue
        is_status = job['platform'] == '51job' and reply.get('id_origin') == 'application_status'
        status_category = {'感兴趣':'interest', '邀面试':'interview', '不合适':'rejection', '不匹配':'rejection'}.get(
            reply['message_id'].rsplit(':', 1)[-1]) if is_status else None
        if is_status and status_category is None and not options.notify.status_change:
            result['suppressed'] += 1
            continue
        category = status_category or reply.get('classification')
        if not category:
            from job_agent.service.reply_classification import rule
            category = (rule(reply['body']) or {}).get('category', 'other')
        if not options.notify.allows(category):
            result['suppressed'] += 1
            continue
        eligible_replies.append((reply, job, stamp, category, is_status))

    today = datetime.now(ZoneInfo(config.engine.timezone))
    tasks = list(_reply_groups(store, eligible_replies, channels, config.notify, today))
    if not tasks:
        return result
    drafts, reviews = {}, {}
    # Slow preparation must not block daily summaries or other outbox senders.
    for group, destination, prior in tasks:
        if channels[destination].type == 'telegram' and concise(config.notify.telegram_topics):
            continue
        reply, job, _, category, is_status = group[0]
        merged = len(group) > 1
        if merged:
            priority = {'interview': 0, 'resume_request': 1, 'question': 2, 'other': 3, 'rejection': 4}
            category = min((item[3] for item in group), key=lambda value: priority.get(value, 3))
        if not is_status and not prior and category != 'rejection':
            from job_agent.service.draft_reply import suggest
            draft_key = tuple(item[0]['id'] for item in group)
            if draft_key not in drafts:
                draft_input = {**group[-1][0], 'body': _merged_body(group, ZoneInfo(config.engine.timezone))} if merged else reply
                drafts[draft_key] = suggest(store,draft_input,config,job=job,category=category)
        if category == 'resume_request' and config.tailor.enabled and job['id'] not in reviews:
            from job_agent.service.tailor import review_summary
            reviews[job['id']] = review_summary(store, config, job['id'])

    with notification_sender(time.monotonic()+50, store):
        # Another sender may have frozen or completed groups during preparation.
        for group, name, prior in _reply_groups(store, eligible_replies, channels, config.notify, today):
            reply, job, stamp, category, is_status = group[0]
            identity = (job['platform'], reply['message_id'])
            key = 'reply:' + digest(*identity)
            merged = len(group) > 1
            if merged:
                priority = {'interview': 0, 'resume_request': 1, 'question': 2, 'other': 3, 'rejection': 4}
                category = min((item[3] for item in group), key=lambda value: priority.get(value, 3))
            body = reply['body']
            if merged:
                zone = ZoneInfo(config.engine.timezone)
                body = _merged_body(group, zone)
            if not is_status and not prior and category != 'rejection':
                draft_key = tuple(item[0]['id'] for item in group)
                draft = drafts.get(draft_key)
                if draft:
                    body += '\n\n建议回复（未发送）：\n' + draft['text']
            if category == 'resume_request' and config.tailor.enabled:
                body += reviews.get(job['id'], '')
            invitation = category == 'interview'
            label = ('📋 51job 状态：' + reply['message_id'].rsplit(':', 1)[-1]) if is_status else {
                'interview': '🎯 面试邀约（待确认）', 'resume_request': '📄 HR 要简历',
                'question': '💬 HR 提问', 'rejection': '🚫 暂不合适',
            }.get(category, '💬 HR 回复')
            if is_status and category == 'interest':
                label = '✨ HR 感兴趣（建议留意电话/App消息）'
            if merged:
                label += f'（合并 {len(group)} 条）'
            title = f"{label} · {job['company']} · {job['title']}"
            link = reply.get('chat_url') or links.get(json.dumps(list(identity))) or job['url'] or ''
            when = stamp.astimezone(ZoneInfo(config.engine.timezone)).strftime('%m-%d %H:%M')
            from job_agent.platforms.spec import PLATFORM_LABELS
            rows = [('平台', PLATFORM_LABELS.get(job['platform'], job['platform']))]
            if is_status:
                rows += [('申请状态', reply['message_id'].rsplit(':', 1)[-1]), ('观测时间', when)]
            else:
                context = job_context_rows(job)
                if category == 'rejection':
                    context = [(label, value) for label, value in context if label in ('薪资', '薪资结构', '城市', '是否双休')]
                rows += context
                rows.append(('回复时间', when))
            if invitation:
                interview_reply = next((item[0] for item in group if item[3] == 'interview'), reply)
                item = invitation_rows.get(interview_reply['id'], {})
                rows += [('面试时间', item.get('time_text') or '未说明'), ('形式', {'online': '线上', 'onsite': '线下', 'phone': '电话'}.get(item.get('form'), '待确认'))]
            if channels[name].type == 'telegram':
                fields = {label: ' '.join(value.split()) for label, value in rows}
                fields['是否双休'] = '双休待确认' if fields.get('是否双休') == '不确定' else fields.get('是否双休', '')
                primary = ('平台', '城市', '薪资', '薪资结构', '是否双休', '回复时间')
                if is_status:
                    primary = ('平台', '申请状态', '观测时间')
                lines = [' · '.join(fields[label] for label in primary if fields.get(label))]
                details = [f'{label}：{fields[label]}' for label in ('要求', '面试时间', '形式') if fields.get(label)]
                if invitation:
                    details.append('需本人决定是否接受。')
                if details:
                    lines.append(' · '.join(details))
                extra = [f'{label}：{fields[label]}' for label in ('作息/福利', '岗位要点') if fields.get(label)]
                if extra:
                    body += '\n\n' + ' · '.join(extra)
                text_prefix = '\n'.join(lines) + '\n'
            else:
                text_prefix = '\n'.join(f'{label}：{value}' for label, value in rows) + '\n'
                if invitation and not is_status:
                    text_prefix += '需本人决定是否接受。\n'
            if is_status:
                # Status rows carry no HR text; the stored body only repeats the table.
                body = '原站没有正文；首次抓取可能是已有状态。'
                text_prefix += '\n'
            else:
                text_prefix += '\nHR 回复：\n'
            if channels[name].type == 'telegram' and concise(config.notify.telegram_topics):
                title = f"{label} · {job['company'][:24]} · {job['title'][:26]}"
                text_prefix = f"{when} · {fields['平台']}\n"
                body = ' '.join(reply['body'].split())[:120] if not is_status else '请查看平台邀约'
            # Fingerprint and transmit using the same destination, even if the
            # environment or the secrets file rotates between network attempts.
            channel = channels[name].model_copy()
            resolve_secret = cache(notify.secret)
            prefix, suffix = 'reply:' + key + ':', ':' + name
            if not allowed(config.notify, channel, 'reply'):
                # A filtered reply is terminal locally and needs no destination credentials.
                with store.transaction():
                    if not prior:
                        ident = store.enqueue_notification(prefix + '0' + suffix, name, title,
                            text_prefix + body, link or None, kind='reply', topic='reply')
                        prior = [{'id': ident}]
                    for entry in prior:
                        suppress(store, entry, config.notify, channel, topic='reply')
                result['suppressed'] += 1
                continue
            if (prior and all(entry['status'] == 'sent' for entry in prior)
                    and any(entry['error'] == 'telegram_topic_suppressed' for entry in prior)):
                result['skipped'] += len(prior)
                continue
            members = ['reply:reply:' + digest(item[1]['platform'], item[0]['message_id']) + ':0:' + name
                       for item in group[1:]]
            try:
                entries = prepare_group(store, prior, prefix=prefix, suffix=suffix,
                    name=name, channel=channel, resolve_secret=resolve_secret, title=title, text_prefix=text_prefix,
                    body=body, url=link or None, reply=reply, is_status=is_status,
                    burst_members=members)
            except GroupError as error:
                # Historical validation cannot turn terminal deliveries into
                # active failures. Pending/failed parts still require proof.
                if (prior and all(entry['status'] == 'sent' for entry in prior)
                        and error.reason in {'legacy_group_unverified', 'group_destination_unverified'}):
                    result['skipped'] += len(prior)
                    continue
                result['failed'] += 1
                anchor = next((entry['id'] for entry in prior
                               if entry['dedupe_key'] == prefix + '0' + suffix),
                              prior[0]['id'] if prior else None)
                if anchor is not None:
                    store.notification_receipt(anchor, {'reply_group_error': error.reason})
                log.warning('reply notification group failed channel=%s notification_id=%s reason=%s action=manual_review_required',
                            name, anchor, error.reason)
                continue
            anchor = entries[0]
            for entry in entries:
                if entry['status'] == 'sent':
                    result['skipped'] += 1
                    continue
                outcome = notify.send_one(channel, entry['title'], entry['body'], entry['url'],
                                          durable=False, resolve_secret=resolve_secret,
                                          topic='reply', notify_settings=config.notify)
                store.notification_result(entry['id'], outcome['success'], outcome.get('error_code',''))
                if not outcome['success']:
                    result['failed'] += 1
                    continue
                result['sent'] += 1
            _finish_burst(store, anchor['id'], name)
    return result


def _reply_groups(store, eligible, channels, notify_settings, today=None):
    """Plan per-channel bursts; persisted groups retain their original retry path."""
    for name in channels:
        compact = channels[name].type == 'telegram' and concise(notify_settings.telegram_topics)
        current = current_messages(store.list_replies()) if compact else set()
        notifications = [row for row in store.notifications(channel=name) if row['kind'] == 'reply']
        owned = set()
        by_prefix = {}
        for row in notifications:
            prefix = row['dedupe_key'].rsplit(':', 2)[0]
            by_prefix.setdefault(prefix, []).append(row)
            try:
                receipt = json.loads(row['receipt'] or '{}')
                if isinstance(receipt, dict) and isinstance(receipt.get('reply_burst'), list):
                    owned.update(key for key in receipt['reply_burst'] if isinstance(key, str))
            except (ValueError, TypeError):
                pass  # prepare_group owns historical receipt validation.
        fresh = {}
        tasks = []
        for item in eligible:
            reply, job, stamp, category, is_status = item
            prefix = 'reply:reply:' + digest(job['platform'], reply['message_id'])
            prior = by_prefix.get(prefix, [])
            if compact and not (prior and all(r['status'] == 'sent' for r in prior)):
                if (job['platform'], reply['message_id']) not in current:
                    continue
                if job['platform'] == 'boss' and today and stamp.astimezone(today.tzinfo).date() < today.date():
                    continue  # Historical items belong only in the verified daily digest.
                if not actionable(category, reply['body']):
                    continue
            if prior:
                tasks.append(([item], name, prior))
            elif prefix + ':0:' + name in owned:
                continue  # The durable anchor will acknowledge this member on success.
            elif is_status or not allowed(notify_settings, channels[name], 'reply'):
                tasks.append(([item], name, []))
            else:
                fresh.setdefault((job['platform'], reply['job_id']), []).append(item)
        for group in fresh.values():
            group.sort(key=lambda item: (item[2], item[0]['id']))
            tasks.append((group, name, []))
        yield from tasks


def _finish_burst(store, anchor_id, name):
    """Acknowledge members only after every frozen anchor chunk is terminal sent."""
    rows = store.notifications(channel=name)
    anchor = next(row for row in rows if row['id'] == anchor_id)
    members = json.loads(anchor['receipt'] or '{}').get('reply_burst', [])
    if not members:
        return
    prefix = anchor['dedupe_key'].rsplit(':', 2)[0] + ':'
    chunks = [row for row in rows if row['dedupe_key'].startswith(prefix)]
    if not chunks or any(row['status'] != 'sent' for row in chunks):
        return
    with store.transaction():
        for key in members:
            ident = store.enqueue_notification(key, name, anchor['title'], '', anchor['url'], kind='reply', topic='reply')
            store.notification_result(ident, True, 'merged_into:' + str(anchor_id))
