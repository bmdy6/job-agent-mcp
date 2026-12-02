"""Persist per-channel, per-chunk receipts in the owned notification outbox."""
import json
import logging
import time
from functools import cache
from datetime import datetime, timezone
import job_agent.notify as notify
from job_agent.notification_topics import allowed, suppress
from job_agent.monitor.repository import sent_jobs
from job_agent.monitor.receipts import digest
from job_agent.monitor.notification_groups import prepare_group, GroupError

log = logging.getLogger(__name__)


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
        jobs = sent_jobs(store)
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
            def existing_group(name):
                prefix, suffix = 'reply:' + key + ':', ':' + name
                return [entry for entry in store.notifications(channel=name)
                        if entry['kind'] == 'reply' and entry['dedupe_key'].startswith(prefix)
                        and entry['dedupe_key'].endswith(suffix)]
            existing = {name: existing_group(name) for name in channels}
            body = reply['body']
            if not is_status and any(not entries for entries in existing.values()):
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
            for name, settings in channels.items():
                # Fingerprint and transmit using the same destination, even if the
                # environment or the secrets file rotates between network attempts.
                channel = settings.model_copy()
                resolve_secret = cache(notify.secret)
                prefix, suffix = 'reply:' + key + ':', ':' + name
                prior = existing[name]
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
                try:
                    entries = prepare_group(store, existing[name], prefix=prefix, suffix=suffix,
                        name=name, channel=channel, resolve_secret=resolve_secret, title=title, text_prefix=text_prefix,
                        body=body, url=link or None, reply=reply, is_status=is_status)
                except GroupError as error:
                    # Historical validation cannot turn terminal deliveries into
                    # active failures. Pending/failed parts still require proof.
                    if (prior and all(entry['status'] == 'sent' for entry in prior)
                            and error.reason in {'legacy_group_unverified', 'group_destination_unverified'}):
                        result['skipped'] += len(prior)
                        continue
                    result['failed'] += 1
                    anchor = next((entry['id'] for entry in existing[name]
                                   if entry['dedupe_key'] == prefix + '0' + suffix),
                                  existing[name][0]['id'] if existing[name] else None)
                    if anchor is not None:
                        store.notification_receipt(anchor, {'reply_group_error': error.reason})
                    log.warning('reply notification group failed channel=%s notification_id=%s reason=%s action=manual_review_required',
                                name, anchor, error.reason)
                    continue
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
    return result
