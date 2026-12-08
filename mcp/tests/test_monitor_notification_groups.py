"""Legacy reply groups must prove completeness without replaying successful parts."""
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_monitor_notification_channels as channels
from job_agent.monitor.notifications import poll_replies
from job_agent.monitor.receipts import digest
from job_agent.notify import channel_identity
from job_agent.store import Store
from job_agent.store.notifications import notification_sender


class ReplyGroupTests(unittest.TestCase):
    setUp = channels.ReplyChannelTests.setUp
    add_reply = channels.ReplyChannelTests.add_reply
    response = channels.ReplyChannelTests.response
    old_title = '历史标题'
    old_prefix = '历史元数据\n\nHR 回复：\n'
    old_url = 'https://example.invalid/original'

    def test_slow_reply_preparation_does_not_hold_outbox_lock(self):
        self.config.tailor.enabled = True
        self.add_reply('请发一份简历')

        def acquire_sender():
            # A separate thread/connection must acquire the real file lock;
            # re-entering with self.store would bypass contention by design.
            with Store(self.store.path) as other:
                with notification_sender(time.monotonic() + 0.05, other):
                    return True

        def suggest(*args, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertTrue(pool.submit(acquire_sender).result(timeout=2))
            return {'text': '草稿内容'}

        def review(*args, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertTrue(pool.submit(acquire_sender).result(timeout=2))
            return '\n定制审核内容'

        with patch('job_agent.service.draft_reply.suggest', side_effect=suggest) as draft, \
             patch('job_agent.service.tailor.review_summary', side_effect=review) as summary, \
             patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            self.assertEqual(poll_replies(self.store, self.config)['sent'], 4)
        draft.assert_called_once()
        summary.assert_called_once()
        for call in send.call_args_list:
            self.assertIn('草稿内容', call.args[2])
            self.assertIn('定制审核内容', call.args[2])

    def test_empty_poll_does_not_acquire_outbox_lock(self):
        with patch('job_agent.store.notifications.notification_sender') as sender:
            self.assertEqual(poll_replies(self.store, self.config),
                             {'sent': 0, 'failed': 0, 'skipped': 0, 'suppressed': 0})
        sender.assert_not_called()

    def legacy(self, body, indices=(0,), *, states=None, draft=None, draft_time=None, cached_text=None, cache=True):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply(body)
        if draft is not None and cache:
            record = {'text': draft if cached_text is None else cached_text}
            if draft_time is not None:
                record['time'] = draft_time
            self.store.append_event(record, source_key='reply-draft:' + str(self.store.list_replies()[0]['id']))
        # Deliberately create the old 1400 UTF-16 sequence without new metadata.
        full = body if draft is None else body + '\n\n建议回复（未发送）：\n' + draft
        chunks, current, units = [], '', 0
        for char in full:
            size = len(char.encode('utf-16-le')) // 2
            if units + size > 1400:
                chunks.append(current)
                current, units = '', 0
            current += char
            units += size
        chunks.append(current)
        root = 'reply:reply:' + digest('boss', 'fixture:reply') + ':'
        for index in indices:
            ident = self.store.enqueue_notification(root + str(index) + ':tg', 'tg', self.old_title,
                self.old_prefix + chunks[index], self.old_url, kind='reply')
            state = (states or {}).get(index, 'sent')
            if state != 'pending':
                self.store.notification_result(ident, state == 'sent', '' if state == 'sent' else 'api_error')
        return chunks

    def run_offline(self):
        with patch('job_agent.service.draft_reply.suggest', side_effect=AssertionError('Legacy recovery must not generate drafts')), \
             patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            result = poll_replies(self.store, self.config)
        return result, send

    def manifest(self):
        root = next(n for n in self.store.notifications() if n['dedupe_key'].endswith(':0:tg'))
        return json.loads(root['receipt']).get('reply_group')

    def assert_unbound_legacy_is_held(self):
        before = self.store.notifications()
        result, send = self.run_offline()
        if all(row['status'] == 'sent' for row in before):
            self.assertEqual(result['failed'], 0)
            self.assertEqual(result['skipped'], len(before))
            send.assert_not_called()
            self.assertEqual(self.store.notifications(), before)
            return
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['sent'], 0)
        send.assert_not_called()
        after = self.store.notifications()
        self.assertEqual([{k: v for k, v in row.items() if k != 'receipt'} for row in after],
                         [{k: v for k, v in row.items() if k != 'receipt'} for row in before])
        self.assertTrue(any(json.loads(row['receipt']).get('reply_group_error') ==
                            'group_destination_unverified' for row in after))
        for row in after:
            receipt = json.loads(row['receipt'])
            self.assertNotIn('reply_group', receipt)
            self.assertNotIn('reply_destination', receipt)

    def test_sent_anchors_do_not_authorize_restoring_a_middle_part(self):
        self.legacy('甲' * 1400 + '乙' * 1400 + '😀' * 60, indices=(0, 2))
        self.store.upsert_job(platform='boss', platform_job_id='fixture', company='新公司',
                              title='新岗位' * 30, url='https://example.invalid/changed')
        self.assert_unbound_legacy_is_held()

    def test_legacy_hole_and_failed_part_preserve_frozen_attempts(self):
        self.legacy('a' * 1400 + 'b' * 1400 + 'c' * 50, indices=(0, 2), states={2: 'failed'})
        self.assert_unbound_legacy_is_held()

    def test_complete_old_single_part_is_marked_complete_without_network(self):
        self.legacy('这条回复本来就是完整单片。')
        before = self.store.notifications()[0]
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 0)
        send.assert_not_called()
        self.assertEqual(self.manifest()['count'], 1)
        self.assertEqual(self.store.notifications()[0]['attempts'], before['attempts'])
        self.assertNotIn('reply_destination', json.loads(self.store.notifications()[0]['receipt']))

    def test_unmatched_legacy_content_is_observable_without_private_text(self):
        self.legacy('PRIVATE original body')
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        self.store.connection.execute('UPDATE replies SET body=?', ('changed content',))
        with self.assertLogs('job_agent.monitor.notifications', level='WARNING') as logs:
            result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['sent'], 0)
        send.assert_not_called()
        receipt = json.loads(self.store.notifications()[0]['receipt'])
        self.assertEqual(receipt['reply_group_error'], 'legacy_group_unverified')
        message = ' '.join(logs.output)
        self.assertIn('manual_review_required', message)
        for private in ('PRIVATE', self.old_title, self.old_url, 'changed content'):
            self.assertNotIn(private, message)

    def test_ambiguous_cached_draft_does_not_guess_missing_tail(self):
        self.legacy('x' * 3000, draft='已有缓存草稿')
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertEqual(json.loads(self.store.notifications()[0]['receipt'])['reply_group_error'], 'legacy_group_unverified')

    def test_unique_cached_draft_proves_body_but_cannot_supply_target(self):
        self.legacy('短回复', draft='缓存草稿' * 500)
        self.assert_unbound_legacy_is_held()

    def test_new_manifest_is_atomic_with_complete_group_and_not_a_delivery_receipt(self):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply('新回复' * 1200)
        with patch('job_agent.notify.send_one', side_effect=RuntimeError('interruption')):
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        rows = self.store.notifications()
        self.assertGreater(len(rows), 1)
        self.assertEqual(self.manifest()['count'], len(rows))
        self.assertEqual(json.loads(rows[0]['receipt'])['reply_destination'], channel_identity(self.config.notify.channels['tg']))
        self.assertEqual({n['status'] for n in rows}, {'pending'})
        self.assertEqual({n['attempts'] for n in rows}, {0})

    def test_manifest_failure_rolls_back_all_new_parts_before_network(self):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply('新回复' * 1200)
        with patch.object(self.store, 'notification_receipt', create=True, side_effect=RuntimeError('storage failure')), \
             patch('job_agent.notify.send_one') as send:
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        self.assertEqual(self.store.notifications(), [])
        send.assert_not_called()

    def test_historical_pending_part_cannot_be_bound_to_current_target(self):
        self.legacy('完整短片', states={0: 'pending'})
        self.assert_unbound_legacy_is_held()

    def test_corrupt_manifest_or_missing_manifest_part_never_sends_guessed_content(self):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply('回复正文' * 900)
        with patch('job_agent.notify.send_one', side_effect=RuntimeError('interruption')):
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        rows = self.store.notifications()
        root = rows[0]
        self.store.connection.execute('DELETE FROM notifications WHERE id=?', (rows[-1]['id'],))
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertEqual(json.loads(self.store.notifications()[0]['receipt'])['reply_group_error'], 'group_manifest_invalid')
        self.assertEqual(self.store.notifications()[0]['attempts'], 0)

    def test_legacy_missing_first_part_leaves_successful_tail_untouched(self):
        self.legacy('a' * 1400 + 'b' * 1400 + 'c' * 30, indices=(1, 2))
        self.assert_unbound_legacy_is_held()

    def test_inconsistent_legacy_metadata_is_not_combined_into_a_guessed_group(self):
        self.legacy('a' * 1400 + 'b' * 1400 + 'c' * 30, indices=(0, 2))
        self.store.connection.execute('UPDATE notifications SET title=? WHERE dedupe_key LIKE ?',
                                      ('different historical title', '%:2:tg'))
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertEqual(len(self.store.notifications()), 2)

    def test_invalid_manifest_json_count_or_payload_is_persistently_blocked(self):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply('回复正文' * 900)
        with patch('job_agent.notify.send_one', side_effect=RuntimeError('interruption')):
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        original = self.store.notifications()[0]
        receipt = json.loads(original['receipt'])
        bad_count = {**receipt, 'reply_group': {**receipt['reply_group'], 'count': 999}}
        cases = [('invalid JSON', '{', original['body']),
                 ('count mismatch', json.dumps(bad_count), original['body']),
                 ('frozen payload changed', original['receipt'], 'changed bytes')]
        for label, encoded, body in cases:
            with self.subTest(reason=label):
                self.store.connection.execute('UPDATE notifications SET receipt=?,body=? WHERE id=?',
                                              (encoded, body, original['id']))
                result, send = self.run_offline()
                self.assertEqual(result['failed'], 1)
                send.assert_not_called()
                self.assertEqual(json.loads(self.store.notifications()[0]['receipt'])['reply_group_error'], 'group_manifest_invalid')
                again, retried = self.run_offline()
                self.assertEqual(again['failed'], 1)
                retried.assert_not_called()

    def test_complete_legacy_manifest_storage_failure_preserves_receipts(self):
        self.legacy('a' * 1400 + 'b' * 1400 + 'c' * 30, indices=(0, 1, 2))
        before = self.store.notifications()
        with patch.object(self.store, 'notification_receipt', side_effect=RuntimeError('manifest storage failure')), \
             patch('job_agent.notify.send_one') as send:
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        self.assertEqual(self.store.notifications(), before)
        send.assert_not_called()

    def test_unbound_sent_parts_must_fit_historical_wecom_after_channel_changes(self):
        from job_agent.monitor.notification_groups import manifest
        channels = self.config.notify.channels.copy()
        self.legacy('甲' * 1400 + '乙' * 100, indices=(0, 1))
        before = self.store.notifications()
        parts = [(row['title'], row['body'], row['url']) for row in before]
        self.assertGreater(len(parts[0][1].encode('utf-8')), 4096)
        # Earlier migration could also have marked a group using the later
        # channel's budget. Its persistence manifest contains no adapter identity.
        for channel in ('tg', 'hook', 'serverchan', 'wecom'):
            for receipt in ({}, {'reply_group': manifest(parts)}):
                with self.subTest(channel=channel, manifest_present=bool(receipt)):
                    self.config.notify.channels = {'tg': channels[channel]}
                    self.store.connection.execute('UPDATE notifications SET receipt=? WHERE id=?',
                                                  (json.dumps(receipt), before[0]['id']))
                    result, send = self.run_offline()
                    self.assertEqual(result['failed'], 0)
                    self.assertEqual(result['skipped'], len(before))
                    send.assert_not_called()
                    after = self.store.notifications()
                    self.assertEqual([{k:v for k,v in r.items() if k != 'receipt'} for r in after],
                                     [{k:v for k,v in r.items() if k != 'receipt'} for r in before])
                    self.assertEqual(json.loads(after[0]['receipt']),
                                     receipt)

    def test_later_draft_with_matching_frozen_prefix_cannot_supply_a_new_tail(self):
        common = '共同前缀' * 600
        self.legacy('短回复', draft=common + '原尾', cached_text=common + '新尾',
                    draft_time='2099-01-01T00:00:00+00:00')
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        before = self.store.notifications()[0]
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['sent'], 0)
        send.assert_not_called()
        after = self.store.notifications()[0]
        self.assertEqual(len(self.store.notifications()), 1)
        self.assertEqual(after['attempts'], before['attempts'])
        self.assertEqual(after['sent_at'], before['sent_at'])
        self.assertEqual(json.loads(after['receipt'])['reply_group_error'], 'legacy_group_unverified')
        self.assertNotIn('reply_group', json.loads(after['receipt']))

    def assert_unreliable_cache_time_is_rejected(self, time_text):
        self.legacy('短回复', draft='缓存草稿' * 600, draft_time=time_text)
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertNotIn('reply_group', json.loads(self.store.notifications()[0]['receipt']))

    def test_cache_without_timezone_is_not_historical_evidence(self):
        self.assert_unreliable_cache_time_is_rejected('2020-01-01T00:00:00')

    def test_cache_with_invalid_time_is_not_historical_evidence(self):
        self.assert_unreliable_cache_time_is_rejected('invalid time')

    def test_cache_provenance_compares_aware_instants_instead_of_strings(self):
        self.legacy('短回复', draft='缓存草稿' * 600,
                    draft_time='2020-01-01T08:00:00+08:00')
        # Equal instants prove the historical body, so only the target is unknown.
        self.store.connection.execute('UPDATE notifications SET created_at=?', ('2020-01-01T00:00:00Z',))
        self.assert_unbound_legacy_is_held()

    def test_cache_must_predate_the_earliest_frozen_part(self):
        self.legacy('短回复', draft='缓存草稿' * 900, indices=(0, 2),
                    draft_time='2020-01-01T00:00:00+00:00')
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        rows = self.store.notifications()
        self.store.connection.execute('UPDATE notifications SET created_at=? WHERE id=?',
                                      ('2021-01-01T00:00:00+00:00', rows[0]['id']))
        self.store.connection.execute('UPDATE notifications SET created_at=? WHERE id=?',
                                      ('2019-01-01T00:00:00+00:00', rows[1]['id']))
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertEqual(len(self.store.notifications()), 2)

    def test_raw_reply_proof_still_works_when_unrelated_cache_time_is_unreliable(self):
        self.legacy('原始短回复')
        self.store.append_event({'text': '不能用于历史的缓存', 'time': 'invalid'},
            source_key='reply-draft:' + str(self.store.list_replies()[0]['id']))
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 0)
        send.assert_not_called()
        self.assertEqual(self.manifest()['count'], 1)

    def test_new_channel_draft_does_not_become_evidence_for_existing_legacy_group(self):
        hook = self.config.notify.channels['hook']
        common = '共同前缀' * 600
        self.legacy('短回复', draft=common + '原尾', cache=False)
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        original = self.store.notifications()[0]
        self.config.notify.channels['hook'] = hook
        self.config.notify.draft_reply = True
        def draft_for_new_channel(store, reply, config, **kwargs):
            text = common + '新尾'
            store.append_event({'text': text, 'time': '2099-01-01T00:00:00+00:00'},
                               source_key='reply-draft:' + str(reply['id']))
            return {'text': text}
        with patch('job_agent.service.draft_reply.suggest', side_effect=draft_for_new_channel), \
             patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            result = poll_replies(self.store, self.config)
        self.assertEqual(result['failed'], 1)
        self.assertGreater(result['sent'], 0)  # The fresh channel owns its own new group.
        self.assertTrue(all(call.args[0].type == 'webhook' for call in send.call_args_list))
        legacy = self.store.notifications(channel='tg')
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0]['attempts'], original['attempts'])
        self.assertNotIn('reply_group', json.loads(legacy[0]['receipt']))
        self.assertEqual(json.loads(legacy[0]['receipt'])['reply_group_error'], 'legacy_group_unverified')


    def test_exact_full_raw_fragment_cannot_prove_there_was_no_draft_tail(self):
        self.legacy('甲' * 1400, draft='未持久化的旧草稿尾部', cache=False)
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        before = self.store.notifications()[0]
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        row = self.store.notifications()[0]
        self.assertNotIn('reply_group', json.loads(row['receipt']))
        self.assertEqual(row['attempts'], before['attempts'])
        self.assertEqual(row['sent_at'], before['sent_at'])

    def test_unavailable_cache_cannot_turn_a_full_boundary_into_a_proven_ending(self):
        self.legacy('甲' * 1400, draft='旧草稿尾部', draft_time='2099-01-01T00:00:00+00:00')
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertNotIn('reply_group', json.loads(self.store.notifications()[0]['receipt']))

    def test_missing_final_raw_fragment_cannot_be_invented_from_remaining_candidate(self):
        self.legacy('甲' * 1400 + '乙' * 1400 + '原文尾部')
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertEqual(len(self.store.notifications()), 1)

    def test_short_final_raw_fragment_proves_ending_but_not_missing_parts_target(self):
        self.legacy('甲' * 1400 + '乙' * 1400 + '冻结原文尾部', indices=(0, 2))
        self.assert_unbound_legacy_is_held()

    def test_manifest_pending_payload_is_checked_before_telegram_to_wecom_switch(self):
        from job_agent.config import WebhookSettings
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply('甲' * 2800 + '短尾')
        with patch('job_agent.notify.send_one', side_effect=RuntimeError('interruption')):
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        rows = self.store.notifications()
        self.store.notification_result(rows[0]['id'], True)
        sent_before = self.store.notifications()[0]
        self.config.notify.channels['tg'] = WebhookSettings(enabled=True, format='wecom', url_env='TEST_HOOK')
        with patch('job_agent.notify.post', side_effect=self.response) as post:
            result = poll_replies(self.store, self.config)
        self.assertEqual(result['sent'], 0)
        self.assertEqual(result['failed'], 1)
        post.assert_not_called()
        after = self.store.notifications()
        self.assertEqual(after[0]['attempts'], sent_before['attempts'])
        self.assertEqual(after[0]['sent_at'], sent_before['sent_at'])
        self.assertEqual([n['status'] for n in after], ['sent', 'pending', 'pending'])
        self.assertEqual(json.loads(after[0]['receipt'])['reply_group_error'], 'group_transport_incompatible')

    def test_manifest_pending_payload_is_checked_on_webhook_format_switch(self):
        from job_agent.config import WebhookSettings
        self.config.notify.channels = {'tg': WebhookSettings(enabled=True, format='generic', url_env='TEST_HOOK')}
        self.add_reply('甲' * 2800 + '短尾')
        with patch('job_agent.notify.send_one', side_effect=RuntimeError('interruption')):
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        before = self.store.notifications()
        self.config.notify.channels['tg'].format = 'wecom'
        with patch('job_agent.notify.post', side_effect=self.response) as post:
            result = poll_replies(self.store, self.config)
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['sent'], 0)
        post.assert_not_called()
        after = self.store.notifications()
        self.assertEqual([(n['body'], n['attempts'], n['status']) for n in after],
                         [(n['body'], n['attempts'], n['status']) for n in before])

    def test_same_ascii_parts_under_two_encodings_keep_the_uncertain_full_boundary(self):
        self.legacy('a' * 1400, draft='不可见的旧草稿尾部', cache=False)
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        self.assertNotIn('reply_group', json.loads(self.store.notifications()[0]['receipt']))

    def test_same_name_destination_drift_cannot_inherit_failed_private_reply(self):
        self.add_reply('私密回复' * 700)
        switches = [('hook', 'TEST_HOOK', 'https://other.example.invalid/target'),
                    ('tg', 'chat_id', 'different-private-chat'),
                    ('tg', 'TEST_TG_TOKEN', 'different-private-bot'),
                    ('serverchan', 'TEST_SENDKEY', 'different-private-key')]
        configured = self.config.notify.channels.copy()
        for index, (source, field, replacement) in enumerate(switches):
            name = 'fixture' + str(index)
            channel = configured[source]
            self.config.notify.channels = {name: channel}
            with self.subTest(source=source, field=field):
                with patch('job_agent.notify.send_one', side_effect=[{'success': True}, {'success': False}]):
                    self.assertEqual(poll_replies(self.store, self.config)['failed'], 1)
                before = self.store.notifications(channel=name)
                self.assertEqual([n['status'] for n in before], ['sent', 'failed'])
                original = channel_identity(channel)
                change = (patch.object(channel, field, replacement) if field == 'chat_id'
                          else patch.dict(os.environ, {field: replacement}))
                with change, self.assertLogs('job_agent.monitor.notifications') as logs, \
                     patch('job_agent.notify.post', side_effect=self.response) as post:
                    result = poll_replies(self.store, self.config)
                self.assertEqual(result['failed'], 1)
                post.assert_not_called()
                after = self.store.notifications(channel=name)
                self.assertEqual([{k:v for k,v in n.items() if k != 'receipt'} for n in before],
                                 [{k:v for k,v in n.items() if k != 'receipt'} for n in after])
                receipt = json.loads(after[0]['receipt'])
                self.assertEqual(receipt['reply_destination'], original)
                self.assertEqual(receipt['reply_group_error'], 'group_destination_changed')
                for private in [replacement, 'synthetic', 'notify.example.invalid', '私密回复']:
                    self.assertNotIn(private, after[0]['receipt'] + ''.join(logs.output))
                # Restoring the exact target permits one retry of the original failure.
                self.store.close()
                self.store = Store()
                with patch('job_agent.notify.post', side_effect=self.response) as post:
                    self.assertEqual(poll_replies(self.store, self.config)['sent'], 1)
                post.assert_called_once()
                self.assertEqual(self.store.notifications(channel=name)[0]['sent_at'], before[0]['sent_at'])

    def test_missing_secret_blocks_first_freeze_and_bound_retry_without_attempt(self):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        channel = self.config.notify.channels['tg']
        self.add_reply('私密短回复')
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    with patch('job_agent.notify.send_one', side_effect=RuntimeError('stop')):
                        with self.assertRaises(RuntimeError):
                            poll_replies(self.store, self.config)
                with patch.dict(os.environ, {channel.bot_token_env: ''}), \
                     self.assertLogs('job_agent.monitor.notifications') as logs, \
                     patch('job_agent.notify.send_one') as send:
                    result = poll_replies(self.store, self.config)
                self.assertEqual(result['failed'], 1)
                self.assertIn('missing_secret', ''.join(logs.output))
                send.assert_not_called()
                rows = self.store.notifications()
                self.assertEqual(len(rows), int(existing))
                if existing:
                    self.assertEqual(rows[0]['attempts'], 0)
                    self.assertEqual(json.loads(rows[0]['receipt'])['reply_group_error'], 'missing_secret')

    def test_manifest_without_binding_can_only_skip_a_complete_sent_group(self):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply('私密短回复')
        with patch('job_agent.notify.send_one', return_value={'success': True}):
            poll_replies(self.store, self.config)
        row = self.store.notifications()[0]
        historical = {'reply_group': json.loads(row['receipt'])['reply_group']}
        self.store.connection.execute('UPDATE notifications SET receipt=?', (json.dumps(historical),))
        self.config.notify.channels['tg'].chat_id = 'different-private-chat'
        with patch('job_agent.notify.secret', side_effect=AssertionError('Skip needs no credentials')):
            result, send = self.run_offline()
        self.assertEqual(result['skipped'], 1)
        send.assert_not_called()
        self.assertNotIn('reply_destination', json.loads(self.store.notifications()[0]['receipt']))
        self.store.connection.execute("UPDATE notifications SET status='pending',sent_at=NULL")
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        receipt = json.loads(self.store.notifications()[0]['receipt'])
        self.assertEqual(receipt['reply_group_error'], 'group_destination_unverified')
        self.assertNotIn('reply_destination', receipt)

    def test_adapter_uses_the_destination_verified_before_the_first_post(self):
        self.config.notify.channels = {'hook': self.config.notify.channels['hook']}
        self.add_reply('分片' * 1000)
        original = os.environ['TEST_HOOK']
        def rotate_after_first_post(url, payload):
            os.environ['TEST_HOOK'] = 'https://changed.example.invalid/private'
            return {}
        with patch.dict(os.environ), patch('job_agent.notify.post', side_effect=rotate_after_first_post) as post:
            self.assertEqual(poll_replies(self.store, self.config)['sent'], 2)
        self.assertEqual([c.args[0] for c in post.call_args_list], [original, original])

    def test_corrupt_destination_receipt_is_not_rebound(self):
        self.config.notify.channels = {'tg': self.config.notify.channels['tg']}
        self.add_reply('私密短回复')
        with patch('job_agent.notify.send_one', side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError):
                poll_replies(self.store, self.config)
        row = self.store.notifications()[0]
        self.store.notification_receipt(row['id'], {'reply_destination': {'unexpected': 'metadata'}})
        result, send = self.run_offline()
        self.assertEqual(result['failed'], 1)
        send.assert_not_called()
        after = self.store.notifications()[0]
        self.assertEqual(after['attempts'], 0)
        self.assertEqual(after['status'], 'pending')
        self.assertEqual(json.loads(after['receipt'])['reply_destination'], {'unexpected': 'metadata'})
