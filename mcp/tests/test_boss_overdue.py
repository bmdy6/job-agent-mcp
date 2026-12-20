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
