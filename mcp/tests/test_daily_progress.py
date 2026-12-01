"""Business progress must reflect saved work across partial platform failures."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from job_agent.config import Settings
from job_agent.service.daily import daily_once


class DailyProgressTests(unittest.TestCase):
    def test_failed_collection_keeps_its_platform_after_followup(self):
        from job_agent.store.state import read_run

        cfg = Settings(daily={'enabled': True, 'deliver_enabled': False},
                       followup={'enabled': True}, notify={'enabled': False})
        collection = {'failed': 3, 'platforms': {
            'boss': {'error': 'collection_timeout'},
            'nowcoder': {'error': 'browser_error'},
            'zhilian': {'error': 'browser_error'},
        }}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp):
            daily_once(config=cfg, collect_fn=lambda: collection)
            report = read_run('daily')
        self.assertEqual((report['status'], report['current_step']), ('failed', 'followup'))
        for source in (report, report['last_failure']):
            self.assertEqual((source.get('platform'), source.get('stage'), source['reason_code']),
                             ('nowcoder', 'collection', 'browser_error'))

    def test_partial_failure_advances_only_with_measured_collection_work(self):
        for stats, advances in [({'details': 2, 'budget_exhausted': True}, True),
                                ({'pages': 1}, True), ({'new': 1}, True),
                                ({'refreshed': 1}, True),
                                ({'operations': 8}, False), ({}, False)]:
            with self.subTest(stats=stats), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp):
                old = (datetime.now().astimezone() - timedelta(minutes=30)).isoformat()
                previous = {'status': 'deferred', 'started_at': old, 'last_progress_at': old}
                cfg = Settings(daily={'enabled': True, 'deliver_enabled': False},
                               followup={'enabled': False}, notify={'enabled': False})
                with patch('job_agent.service.daily.read_run', return_value=previous), patch('job_agent.service.daily.send', return_value=[]):
                    result = daily_once(config=cfg, collect_fn=lambda: {
                        'platforms': {'boss': stats, 'zhilian': {'error': 'risk_control_paused'}}, 'failed': 1})
                self.assertEqual(result['last_progress_at'] != old, advances)
