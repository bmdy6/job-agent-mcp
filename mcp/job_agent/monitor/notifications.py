"""Persist per-channel, per-chunk receipts in the owned notification outbox."""
import json
import time
from datetime import datetime, timezone
import job_agent.notify as notify
from job_agent.monitor.repository import monitor_jobs
from job_agent.monitor.receipts import digest


def poll_replies(store, config, *, wait_for_classification=False):
    result = {'sent': 0, 'failed': 0, 'skipped': 0, 'suppressed': 0}
    channels = {name: c for name, c in config.notify.channels.items() if c.enabled}
    if not config.notify.enabled or not channels:
        return result
    from job_agent.store.notifications import notification_sender
    with notification_sender(time.monotonic()+50, store):
        policy = store.monitor_policy({'activated_at': time.time(),
            'backfill_hours': config.engine.monitor.backfill_hours,
            'cutoff': time.time()-config.engine.monitor.backfill_hours*3600})
        jobs = monitor_jobs(store)
        from job_agent.store.signals import invitations
        invitation_rows = {i['reply_id']:i for i in invitations(store)}
        links = store.monitor_state().get('_links', {})
        seen = set()
        for reply in store.list_replies():
            job = jobs.get(reply['job_id'])
            if not job or reply['direction'] != 'inbound':
                continue
            options = config.engine.monitor.for_platform(job['platform'])
            if not config.engine.monitor.enabled(job['platform']):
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
            status_category = {'邀面试':'interview', '不合适':'rejection', '不匹配':'rejection'}.get(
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
            key = 'reply:' + digest(*identity)
            body = reply['body']
            if not is_status:
                from job_agent.service.draft_reply import suggest
                draft = suggest(store,reply,config,job=job,category=category)
                if draft:
                    body += '\n\n建议回复（未发送）：\n' + draft['text']
            invitation = category == 'interview'
            label = ('📋 51job 状态：' + reply['message_id'].rsplit(':', 1)[-1]) if is_status else '🎯 面试邀约（待确认）' if invitation else '💬 HR 回复'
            title = f"{label} · {job['company']} · {job['title']}"
            link = reply.get('chat_url') or links.get(json.dumps(list(identity))) or job['url'] or ''
            from zoneinfo import ZoneInfo
            when = stamp.astimezone(ZoneInfo(config.engine.timezone)).strftime('%m-%d %H:%M')
            from job_agent.textfmt import kv
            from job_agent.platforms.spec import PLATFORM_LABELS
            rows = [('平台', PLATFORM_LABELS.get(job['platform'], job['platform'])),
                    ('公司', job['company'][:100]), ('岗位', job['title'][:100])]
            if is_status:
                rows += [('申请状态', reply['message_id'].rsplit(':', 1)[-1]), ('观测时间', when)]
            else:
                rows.append(('回复时间', when))
            if invitation:
                item = invitation_rows.get(reply['id'], {})
                rows += [('面试时间', item.get('time_text') or '未说明'), ('形式', item.get('form', 'unknown'))]
            text_prefix = kv(rows) + '\n'
            if is_status:
                # Status rows carry no HR text; the stored body only repeats the table.
                body = '原站没有正文；首次抓取可能是已有状态。'
                text_prefix += '\n'
            else:
                text_prefix += ('需本人决定是否接受。\n' if invitation else '') + '\nHR 回复：\n'
            overhead = title[:100] + '\n\n' + text_prefix + ('\n\n' + link if link else '')
            for name, channel in channels.items():
                prefix, suffix = 'reply:' + key + ':', ':' + name
                def group():
                    return [entry for entry in store.notifications(channel=name)
                            if entry['kind'] == 'reply' and entry['dedupe_key'].startswith(prefix)
                            and entry['dedupe_key'].endswith(suffix)]
                entries = group()
                if not entries:
                    # Telegram's historical 1400 UTF-16 chunks retain their
                    # receipt keys. WeCom bounds the full payload in UTF-8 bytes.
                    encoding = 'utf-8' if channel.type == 'webhook' and channel.format == 'wecom' else 'utf-16-le'
                    unit = 1 if encoding == 'utf-8' else 2
                    # Keep boundaries stable with or without an observed run.
                    run_suffix = '\n\n运行编号：' + '0' * 8
                    budget = 4096 - len((overhead + run_suffix).encode(encoding)) // unit
                    limit = 1400 if encoding == 'utf-16-le' else budget
                    sizes = [len(character.encode(encoding)) // unit for character in body]
                    if budget <= 0 or any(size > min(limit, budget) for size in sizes):
                        result['failed'] += 1
                        continue
                    chunks, chunk, units = [], [], 0
                    for character, size in zip(body, sizes):
                        if units + size > limit:
                            chunks.append(''.join(chunk))
                            chunk, units = [], 0
                        chunk.append(character)
                        units += size
                    chunks.append(''.join(chunk))
                    if any(len(chunk.encode(encoding)) // unit > budget for chunk in chunks):
                        result['failed'] += 1
                        continue
                    # Freeze the complete group before any network I/O. A failed
                    # chunk must not be repartitioned after metadata/drafts change.
                    with store.transaction():
                        for index, chunk in enumerate(chunks):
                            store.enqueue_notification(prefix + str(index) + suffix,
                                name, title, text_prefix + chunk, link or None, kind='reply')
                    entries = group()
                for entry in entries:
                    if entry['status'] == 'sent':
                        result['skipped'] += 1
                        continue
                    outcome = notify.send_one(channel, entry['title'], entry['body'], entry['url'], durable=False)
                    store.notification_result(entry['id'], outcome['success'], outcome.get('error_code',''))
                    if not outcome['success']:
                        result['failed'] += 1
                        continue
                    result['sent'] += 1
    return result
