"""Reply outbox acceptance with real adapters and fake user-only transport."""
import copy
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.monitor.notifications import poll_replies
from job_agent.notify import SendError
from job_agent.store import Store


class ReplyChannelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, JOB_AGENT_HOME=self.temp.name,
            TEST_TG_TOKEN='synthetic-token', TEST_HOOK='https://notify.example.invalid/user',
            TEST_SENDKEY='synthetic-key')
        self.env.start()
        self.addCleanup(self.env.stop)
        self.store = Store()
        self.addCleanup(lambda: self.store.close())
        self.job = self.store.upsert_job(platform='boss', platform_job_id='fixture', company='示例公司', title='示例岗位')
        self.store.record_delivery(self.job, status='sent')
        self.config = Settings.model_validate({'notify': {'enabled': True, 'channels': {
            'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'synthetic', 'bot_token_env': 'TEST_TG_TOKEN'},
            'hook': {'type': 'webhook', 'enabled': True, 'url_env': 'TEST_HOOK'},
            'wecom': {'type': 'webhook', 'enabled': True, 'format': 'wecom', 'url_env': 'TEST_HOOK'},
            'serverchan': {'type': 'webhook', 'enabled': True, 'format': 'serverchan', 'sendkey_env': 'TEST_SENDKEY'},
            'disabled': {'type': 'webhook', 'enabled': False, 'url_env': 'MUST_NOT_RESOLVE'}}}})
        from datetime import datetime, timezone
        self.stamp = datetime.fromtimestamp(time.time(), timezone.utc).isoformat()

    def add_reply(self, body='邀请你明天下午三点参加线上面试'):
        self.store.add_reply(self.job, message_id='fixture:reply', direction='inbound', body=body, occurred_at=self.stamp)

    def response(self, url, payload, headers=None):
        return {'ok': True, 'code': 0, 'errcode': 0}

    def test_webhook_only_uses_owned_outbox_and_existing_adapter(self):
        self.config.notify.channels = {'hook': self.config.notify.channels['hook']}
        self.add_reply()
        with patch('job_agent.notify.post', side_effect=self.response) as post:
            self.assertEqual(poll_replies(self.store, self.config)['sent'], 1)
        self.assertEqual(post.call_args.args[0], 'https://notify.example.invalid/user')
        self.assertIn('邀请', post.call_args.args[1]['text'])
        self.assertEqual([(n['channel'], n['status'], n['kind']) for n in self.store.notifications()], [('hook', 'sent', 'reply')])

    def test_all_enabled_formats_receive_each_chunk_and_restart_only_retries_failed_chunk(self):
        body = '邀请你明天下午三点参加线上面试。' + '回复正文' * 700 + '😀' * 100
        self.add_reply(body)
        calls = []
        def transport(url, payload, headers=None):
            calls.append((url, payload))
            if 'markdown' in payload and 'failed_once' not in self.__dict__:
                self.failed_once = True
                raise SendError('api_error')
            return self.response(url, payload)
        with patch('job_agent.notify.post', side_effect=transport):
            result = poll_replies(self.store, self.config)
        records = self.store.notifications()
        parts = len([n for n in records if n['channel'] == 'hook'])
        self.assertGreater(parts, 1)
        self.assertEqual({n['channel'] for n in records}, {'hook', 'tg', 'wecom', 'serverchan'})
        self.assertEqual(result['sent'], len(records) - 1)
        self.assertEqual(result['failed'], 1)
        wecom_text = [payload['markdown']['content'] for _, payload in calls if 'markdown' in payload]
        delivered = ''.join(text.split('HR 回复：\n', 1)[1].split('\n\n运行编号：', 1)[0] for text in wecom_text)
        self.assertEqual(delivered, body)
        for field in ('text', 'desp'):
            payloads = [payload for url, payload in calls if field in payload]
            if field == 'text':
                payloads = [payload for payload in payloads if 'chat_id' in payload]
            attempted = ''.join(payload[field].split('HR 回复：\n', 1)[1] for payload in payloads)
            self.assertEqual(attempted, body)
        self.assertTrue(all(len(text.encode('utf-8')) <= 4096 for text in wecom_text))
        failed = next(n for n in records if n['status'] == 'failed')
        self.assertEqual(failed['channel'], 'wecom')
        for channel in ('hook', 'tg', 'wecom', 'serverchan'):
            chunks = [n['body'].split('HR 回复：\n', 1)[1] for n in records if n['channel'] == channel]
            self.assertEqual(''.join(chunks), body)
        self.store.close()
        self.store = Store()
        with patch('job_agent.notify.post', side_effect=self.response) as post, \
                patch('job_agent.observability.current_run_id', return_value='12345678' * 4):
            self.assertEqual(poll_replies(self.store, self.config)['sent'], 1)
            self.assertEqual(poll_replies(self.store, self.config)['sent'], 0)
        post.assert_called_once()
        self.assertIn('markdown', post.call_args.args[1])
        retried_text = post.call_args.args[1]['markdown']['content'].split('\n\n', 1)[1].split('\n\n运行编号：', 1)[0]
        from job_agent.notify import strip_fences
        self.assertEqual(retried_text, strip_fences(failed['body']))
        self.assertEqual({n['status'] for n in self.store.notifications()}, {'sent'})
        self.assertEqual(next(n for n in self.store.notifications() if n['id'] == failed['id'])['attempts'], 2)

    def test_disabled_global_never_enqueues_or_resolves_secrets(self):
        self.add_reply()
        self.config.notify.enabled = False
        with patch('job_agent.notify.post') as post:
            self.assertEqual(poll_replies(self.store, self.config)['sent'], 0)
        post.assert_not_called()
        self.assertEqual(self.store.notifications(), [])

    def test_unknown_timezone_remains_suppressed_without_guessing(self):
        self.stamp = '2026-11-29T10:00:00'
        self.add_reply()
        with patch('job_agent.notify.post') as post:
            self.assertEqual(poll_replies(self.store, self.config)['suppressed'], 1)
        post.assert_not_called()
        self.assertEqual(self.store.notifications(), [])

    def test_failed_chunk_retries_frozen_group_after_job_metadata_changes(self):
        self.config.notify.channels = {'wecom': self.config.notify.channels['wecom']}
        self.add_reply('邀请你参加线上面试。' + '正文内容' * 900)
        attempts = []
        def transport(url, payload, headers=None):
            attempts.append(copy.deepcopy(payload))
            if len(attempts) == 1:
                raise SendError('api_error')
            return self.response(url, payload)
        with patch('job_agent.notify.post', side_effect=transport):
            first = poll_replies(self.store, self.config)
        frozen = self.store.notifications()
        self.assertGreaterEqual(len(frozen), 3)
        self.assertEqual(first['failed'], 1)
        self.assertEqual(frozen[0]['status'], 'failed')
        self.assertTrue(all(n['status'] == 'sent' for n in frozen[1:]))
        self.store.upsert_job(platform='boss', platform_job_id='fixture',
            company='更新后的公司名' * 10, title='新岗位名' * 20,
            url='https://jobs.example.invalid/changed-link')
        self.store.close()
        self.store = Store()
        with patch('job_agent.notify.post', side_effect=transport):
            retried = poll_replies(self.store, self.config)
        self.assertEqual(retried['sent'], 1)
        self.assertEqual(retried['failed'], 0)
        self.assertEqual(attempts[-1], attempts[0])
        after = self.store.notifications()
        self.assertEqual(len(after), len(frozen))
        self.assertEqual([(n['title'], n['body'], n['url']) for n in after],
                         [(n['title'], n['body'], n['url']) for n in frozen])
        self.assertEqual({n['status'] for n in after}, {'sent'})

    def test_tiny_wecom_budget_rejects_whole_group_before_empty_or_partial_send(self):
        from job_agent.textfmt import kv
        self.config.notify.channels = {'wecom': self.config.notify.channels['wecom']}
        # Match the ordinary non-invitation prefix, leaving exactly one byte.
        title = '💬 HR 回复 · 示例公司 · 示例岗位'
        # Derive budget from the generated timestamp rather than clock assumptions.
        from datetime import datetime
        from zoneinfo import ZoneInfo
        when = datetime.fromisoformat(self.stamp).astimezone(ZoneInfo(self.config.engine.timezone)).strftime('%m-%d %H:%M')
        prefix = kv([('平台', 'BOSS'), ('公司', '示例公司'), ('岗位', '示例岗位'), ('回复时间', when)]) + '\n\nHR 回复：\n'
        suffix = '\n\n运行编号：' + '0' * 8
        base = title + '\n\n' + prefix + '\n\n' + suffix
        for body, budget in [('😀', 1), ('a😀', 1), ('😀', 0), ('😀', -1)]:
            with self.subTest(body=body, budget=budget):
                link = 'https://example.invalid/' + 'x' * (4096 - len(base.encode('utf-8')) - len('https://example.invalid/') - budget)
                self.store.upsert_job(platform='boss', platform_job_id='fixture', url=link)
                self.store.add_reply(self.job, message_id='tiny:' + str(budget) + body,
                    direction='inbound', body=body, occurred_at=self.stamp)
                # Isolate each malformed group's outcome while retaining the job.
                with patch('job_agent.notify.post', side_effect=self.response) as post:
                    result = poll_replies(self.store, self.config)
                self.assertEqual(result['sent'], 0)
                self.assertGreater(result['failed'], 0)
                post.assert_not_called()
                self.assertEqual(self.store.notifications(), [])

    def test_entire_group_is_frozen_before_first_send_for_telegram_and_wecom(self):
        self.add_reply('邀请你参加线上面试。' + '正文内容' * 900)
        channels = self.config.notify.channels.copy()
        for name in ('tg', 'wecom'):
            with self.subTest(channel=name):
                self.config.notify.channels = {name: channels[name]}
                with patch('job_agent.notify.send_one', side_effect=RuntimeError('simulated process interruption')):
                    with self.assertRaises(RuntimeError):
                        poll_replies(self.store, self.config)
                frozen = self.store.notifications(channel=name)
                self.assertGreaterEqual(len(frozen), 3)
                self.assertEqual({n['status'] for n in frozen}, {'pending'})
                if name == 'tg':
                    chunks = [n['body'].split('HR 回复：\n', 1)[1] for n in frozen]
                    self.assertTrue(all(len(c.encode('utf-16-le')) // 2 == 1400 for c in chunks[:-1]))
                self.store.upsert_job(platform='boss', platform_job_id='fixture',
                    company='公司变更' * 10, title='岗位变更' * 20,
                    url='https://jobs.example.invalid/updated')
                with patch('job_agent.notify.send_one', return_value={'success': True}) as send:
                    result = poll_replies(self.store, self.config)
                self.assertEqual(result['sent'], len(frozen))
                self.assertEqual([call.args[1:4] for call in send.call_args_list],
                                 [(n['title'], n['body'], n['url']) for n in frozen])
