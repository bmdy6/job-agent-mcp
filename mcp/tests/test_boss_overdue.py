import unittest
from datetime import datetime, timezone
from job_agent.monitor.overdue import candidates
from job_agent.platforms.boss.replies import expand_list


class Followup(unittest.TestCase):
    def test_cross_day(self):
        now = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
        ask = dict(platform='boss', message_id='a:1', occurred_at='2026-12-19T23:59:00+00:00',
                   direction='inbound', classification='resume_request', body='方便发一份简历吗？')
        def check(rows, live='1'):
            return list(candidates(rows, {'a': live}, now))
        self.assertEqual(len(check([ask, ask])), 1)
        self.assertFalse(check([ask], '2'))
        self.assertFalse(check([dict(ask, occurred_at=now.isoformat())]))
        self.assertFalse(check([dict(ask, body='很遗憾，简历已入库')]))
        for text in ['好的', '[已发送简历]']:
            reply = dict(ask, message_id='a:2', direction='outbound', body=text,
                         occurred_at='2026-12-20T01:00:00+00:00')
            self.assertFalse(check([reply, ask]))
            self.assertFalse(check([ask, reply], '2'))

    def test_next_page(self):
        class Page:
            def evaluate(self, js):
                if 'boss.list' in js:
                    return {'complete': True, 'rows': list(range(101))}
                return {"ok": True}
        self.assertEqual(len(expand_list(Page(), list(range(100)), pause=lambda: None)), 101)

    def test_digest_receipt_survives_restart(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from job_agent.config import Settings
        from job_agent.monitor.overdue import remind
        from job_agent.store import Store

        config = Settings.model_validate({'notify': {'enabled': True, 'channels': {
            'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'fake'}}}})
        cursor = SimpleNamespace(live_inbound={'a': '1'})
        rows = [dict(job_id=1, platform='boss', message_id='a:1', occurred_at='2020-01-01T00:00:00Z',
                     direction='inbound', classification='question', body='在哪？')]
        with tempfile.TemporaryDirectory() as tmp, patch('job_agent.notify.send_one',
                                                         return_value={'success': True}) as send:
            for _ in range(2):
                store = Store(Path(tmp) / 'test.sqlite3')
                try:
                    with patch.object(store, 'list_replies', return_value=rows), patch.object(
                            store, 'list_monitor_jobs', return_value=[dict(id=1, company='测试')]):
                        remind(store, config, cursor)
                finally:
                    store.close()
            send.assert_called_once()

    def test_action_only(self):
        from job_agent.monitor.overdue import actionable, concise, current_messages
        ask = dict(platform='boss', message_id='a:1', occurred_at='2026-12-19T23:59:00+00:00',
                   direction='inbound', classification='resume_request', body='方便发一份简历吗？', job_id=1)
        self.assertFalse(actionable('interview', '简历收到了，如果合适会安排面试'))
        self.assertFalse(actionable('other', '您好'))
        self.assertTrue(actionable('interview', '明天能来面试吗？'))
        self.assertTrue(actionable('question', '暂不在本地的话，可以线上聊吗？'))
        self.assertTrue(concise(['user_action', 'reply']))
        for body in ['好的', '[已发送简历]']:
            sent = dict(ask, direction='outbound', message_id='a:2', body=body,
                        occurred_at='2026-12-20T00:00:00+00:00')
            for rows in [[ask, sent], [sent, ask], [ask, sent, ask]]:
                self.assertNotIn(('boss', 'a:1'), current_messages(rows))

    def test_compact_live_then_next_day(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from datetime import timedelta
        from job_agent.config import Settings
        from job_agent.monitor.notifications import poll_replies
        from job_agent.monitor.overdue import remind
        from job_agent.store import Store

        config = Settings(notify={'enabled': True, 'telegram_topics': ['reply', 'user_action'],
                                  'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
        cursor = SimpleNamespace(live_inbound={'a': '1'})
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'test.sqlite3') as store, \
                patch('job_agent.notify.secret', return_value='fixture'), \
                patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            job = store.upsert_job(platform='boss', platform_job_id='j', company='公司', title='工程师')
            store.record_delivery(job, status='sent')
            store.add_reply(job, message_id='a:1', direction='inbound', body='明天能来面试吗？',
                            occurred_at=now.isoformat())
            store.connection.execute("update replies set classification='interview'")
            for _ in range(2):
                poll_replies(store, config)
            send.assert_called_once()
            self.assertIn('面试', send.call_args.args[1])
            self.assertLess(len(send.call_args.args[2]), 64)
            self.assertEqual(remind(store, config, cursor), (0, 0))
            with patch('job_agent.monitor.overdue.datetime', wraps=datetime) as clock:
                clock.now.side_effect = lambda zone: (now + timedelta(days=1)).astimezone(zone)
                self.assertEqual(remind(store, config, cursor), (1, 0))
                self.assertEqual(remind(store, config, cursor), (0, 0))
                store.add_reply(job, message_id='a:2', direction='outbound', body='[已发送简历]',
                                occurred_at=(now+timedelta(hours=1)).isoformat())
                clock.now.side_effect = lambda zone: (now + timedelta(days=2)).astimezone(zone)
                self.assertEqual(remind(store, config, cursor), (0, 0))
            self.assertEqual(send.call_count, 2)
