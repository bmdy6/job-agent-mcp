"""Business progress must reflect saved work across partial platform failures."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from job_agent.config import Settings
from job_agent.service.daily import daily_once


class DailyProgressTests(unittest.TestCase):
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
