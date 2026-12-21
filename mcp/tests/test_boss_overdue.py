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

    def test_irrelevant_cold_inbound_and_stale_overdue_are_suppressed(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from datetime import timedelta
        from job_agent.config import Settings
        from job_agent.monitor.notifications import poll_replies
        from job_agent.monitor.overdue import remind
        from job_agent.store import Store

        config = Settings.model_validate({
            'notify': {
                'enabled': True,
                'telegram_topics': ['reply', 'user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}},
            },
            'collect': {
                'filters': {
                    'title_include': ['AI应用', 'Agent', '大模型'],
                    'title_exclude': ['实习', '销售'],
                    'company_exclude': ['示例银行'],
                    'fit': {'allowed_cities': ['苏州', '上海', '杭州']},
                },
            },
        })
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'test.sqlite3') as store, \
                patch('job_agent.notify.secret', return_value='fixture'), \
                patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            # 1. Irrelevant cold inbound spam (never applied, excluded company + unmatched title)
            spam = store.track_inbound_job(platform='boss', platform_job_id='spam1',
                                           company='示例银行信用卡中心', title='大堂业务助理')
            store.add_reply(spam['id'], message_id='c_spam:1', direction='inbound',
                            body='您好，需要我介绍一下工作内容吗？', occurred_at=now.isoformat())
            # 2. Cold inbound outside allowed city
            far = store.track_inbound_job(platform='boss', platform_job_id='far1',
                                          company='外地示例科技', title='AI应用开发工程师')
            store.connection.execute("UPDATE jobs SET city='宁波' WHERE id=?", (far['id'],))
            store.add_reply(far['id'], message_id='c_far:1', direction='inbound',
                            body='方便发份简历吗？', occurred_at=now.isoformat())
            # 3. Relevant cold inbound AI job in allowed city -> MUST notify
            good_cold = store.track_inbound_job(platform='boss', platform_job_id='good1',
                                                company='苏州星云示例', title='AI应用开发工程师')
            store.connection.execute("UPDATE jobs SET city='苏州' WHERE id=?", (good_cold['id'],))
            store.add_reply(good_cold['id'], message_id='c_good:1', direction='inbound',
                            body='方便发份简历吗？', occurred_at=now.isoformat())
            # 4. Engaged job that is 10 days old -> expires from concise overdue digest
            old_job = store.upsert_job(platform='boss', platform_job_id='old1',
                                       company='老公司', title='AI应用开发工程师')
            store.record_delivery(old_job, status='sent')
            store.add_reply(old_job, message_id='c_old:1', direction='inbound',
                            body='在哪？', occurred_at=(now - timedelta(days=10)).isoformat())
            store.connection.execute("UPDATE replies SET classification='question'")

            # Live notification only sends the relevant AI job, never the bank/far spam.
            res = poll_replies(store, config)
            self.assertEqual(res['sent'], 1)
            self.assertIn('苏州星云示例', send.call_args.args[1])

            # Next-day overdue digest only includes good_cold (relevant & <= 7 days),
            # never spam, far, or 10-day-old zombie.
            cursor = SimpleNamespace(live_inbound={'c_spam': '1', 'c_far': '1', 'c_good': '1', 'c_old': '1'})
            with patch('job_agent.monitor.overdue.datetime', wraps=datetime) as clock:
                clock.now.side_effect = lambda zone: (now + timedelta(days=1)).astimezone(zone)
                self.assertEqual(remind(store, config, cursor), (1, 0))
            digest_title, digest_body = send.call_args.args[1], send.call_args.args[2]
            self.assertIn('BOSS 待回复 · 1 条', digest_title)
            self.assertIn('苏州星云示例 · AI应用开发工程师', digest_body)
            self.assertNotIn('示例银行', digest_body)
            self.assertNotIn('外地示例科技', digest_body)
            self.assertNotIn('老公司', digest_body)
