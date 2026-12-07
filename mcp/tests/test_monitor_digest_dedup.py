"""Display-only folding through SQLite, the outbox and fake Telegram transport."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.monitor.notifications import poll_replies
from job_agent.monitor.receipts import digest
from job_agent.monitor.repository import ingest
from job_agent.platforms.base import ReplyEvent
from job_agent.store import Store


class DigestDedupTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=home.name, TEST_TG_TOKEN='synthetic-token')
        env.start(); self.addCleanup(env.stop)
        self.now = datetime(2026, 12, 7, 8, 4, tzinfo=timezone.utc).timestamp()
        clock = patch('job_agent.monitor.notifications.time.time', return_value=self.now)
        clock.start(); self.addCleanup(clock.stop)
        draft = patch('job_agent.service.draft_reply.suggest', return_value=None)
        draft.start(); self.addCleanup(draft.stop)
        self.store = Store()
        self.addCleanup(self.store.close)
        self.config = Settings.model_validate({
            'notify': {'enabled': True, 'channels': {'tg': {
                'type': 'telegram', 'enabled': True, 'chat_id': 'synthetic',
                'bot_token_env': 'TEST_TG_TOKEN'}}},
            'engine': {'timezone': 'Asia/Shanghai', 'monitor': {'platforms': ['maimai']}}})

    def add(self, bodies, *, cid='42', stamps=None):
        events = [ReplyEvent('maimai', f'{cid}:{i}', f'maimai-chat:{cid}', '示例公司', '示例岗位',
            'incoming', body, stamps[i] if stamps else self.now, '', {'recruitment': True})
            for i, body in enumerate(bodies)]
        self.assertEqual(ingest(self.store, 'maimai', events), len(events))
        return events

    def send(self):
        with patch('job_agent.notify.post', return_value={'ok': True}) as post:
            self.assertEqual(poll_replies(self.store, self.config)['failed'], 0)
        return [call.args[1]['text'] for call in post.call_args_list]

    def test_same_second_distinct_ids_fold_without_changing_replies_or_receipt_keys(self):
        body = '我们正在招工程师，方便发一份简历吗？'
        events = self.add([body] * 3)
        before = self.store.list_replies()
        texts = self.send()
        self.assertEqual(len(texts), 1)
        self.assertIn('HR 要简历（合并 3 条）', texts[0])
        self.assertEqual(texts[0].split('HR 回复：\n')[1], f'[16:04] {body}（×3）')
        self.assertEqual(self.store.list_replies(), before)
        self.assertEqual(ingest(self.store, 'maimai', events), 0)
        keys = {'reply:reply:' + digest('maimai', event.message_id) + ':0:tg' for event in events}
        rows = self.store.notifications()
        self.assertEqual({row['dedupe_key'] for row in rows}, keys)
        self.assertEqual({row['status'] for row in rows}, {'sent'})
        self.assertEqual(self.send(), [])
        self.assertEqual(self.store.notifications(), rows)

    def test_whitespace_normalization_keeps_first_body_time_and_unique_order(self):
        first = '  我们正在招\r\n工程师，\t方便发简历吗？  '
        self.add([first, '请联系招聘经理', '我们正在招 工程师， 方便发简历吗？',
                  '我们正在招 工程师，方便发简历吗？'],
                 stamps=[self.now-120, self.now-60, self.now, self.now])
        before = self.store.list_replies()
        text, = self.send()
        self.assertEqual(text.split('HR 回复：\n')[1],
            f'[16:02] {first}（×2）\n[16:03] 请联系招聘经理\n[16:04] 我们正在招 工程师，方便发简历吗？')
        self.assertEqual(self.store.list_replies(), before)

    def test_punctuation_and_case_differences_are_not_folded(self):
        bodies = ['HR 请发简历', 'hr 请发简历', 'HR 请发简历。']
        self.add(bodies)
        text, = self.send()
        self.assertEqual(text.split('HR 回复：\n')[1], '\n'.join('[16:04] ' + body for body in bodies))

    def test_same_body_in_other_conversation_is_not_folded_together(self):
        self.add(['请发简历'] * 2)
        self.add(['请发简历'], cid='43')
        texts = self.send()
        self.assertEqual(len(texts), 2)
        bodies = [text.split('HR 回复：\n')[1] for text in texts]
        self.assertCountEqual(bodies, ['[16:04] 请发简历（×2）', '请发简历'])

    def test_failed_burst_retries_frozen_folded_body_and_acknowledges_all_members(self):
        self.add(['请发简历'] * 3)
        before = self.store.list_replies()
        with patch('job_agent.notify.send_one', return_value={'success': False, 'error_code': 'api_error'}):
            self.assertEqual(poll_replies(self.store, self.config)['failed'], 1)
        anchor, = self.store.notifications()
        self.assertEqual(len(json.loads(anchor['receipt'])['reply_burst']), 2)
        self.assertTrue(anchor['body'].endswith('[16:04] 请发简历（×3）'))
        self.store.close()
        self.store = Store()
        self.addCleanup(self.store.close)
        text, = self.send()
        self.assertIn(anchor['body'], text)
        self.assertEqual(self.store.list_replies(), before)
        self.assertEqual(len(self.store.notifications()), 3)
        self.assertEqual({row['status'] for row in self.store.notifications()}, {'sent'})
        self.assertEqual(self.send(), [])
