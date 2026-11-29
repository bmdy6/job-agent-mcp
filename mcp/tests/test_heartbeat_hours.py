"""Heartbeat respects monitor hours: no night alerts, no "ok" as a cause."""
from state_helpers import write_state_file
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from job_agent.config import Settings
from job_agent.service import heartbeat

TZ = ZoneInfo('Asia/Shanghai')


def at(hour, minute=0, day=29):
    return datetime(2026, 11, day, hour, minute, tzinfo=TZ).timestamp()


class HeartbeatHoursTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.config = Settings()
        self.config.daily.enabled = False
        self.config.engine.monitor.allowed_hours = ('08:00', '24:00')

    def runtime(self, last, platforms=None):
        write_state_file(self.home/'monitor-runtime.json', json.dumps({
            'state': 'running', 'last_success_at': last, 'result': {}, 'platforms': platforms or {}}))

    def test_idle_monitor_at_night_is_not_stale(self):
        self.runtime(at(23, 59, day=28))
        for hour in (0, 3, 7):
            self.assertEqual(heartbeat.problems(self.config, self.home, at(hour, 30)), {}, hour)

    def test_morning_counts_from_window_opening(self):
        self.runtime(at(23, 59, day=28))
        self.assertEqual(heartbeat.problems(self.config, self.home, at(8, 5)), {})
        found = heartbeat.problems(self.config, self.home, at(8, 30))
        self.assertIn('monitor_stale', found)
        self.assertNotIn('原因码：ok', found['monitor_stale'])
        self.assertIn('no_successful_poll', found['monitor_stale'])
        self.assertIn('11-28 23:59', found['monitor_stale'])

    def test_failing_platform_is_quiet_at_night_and_reported_by_day(self):
        row = {'count': 5, 'stage': 'session_preflight', 'reason_code': 'session_unknown',
               'last_success_at': at(23, 56, day=28)}
        self.runtime(at(23, 59, day=28), {'boss': row})
        self.assertEqual(heartbeat.problems(self.config, self.home, at(3)), {})
        self.runtime(at(9, 0), {'boss': row})
        self.assertIn('monitor_boss', heartbeat.problems(self.config, self.home, at(9, 30)))


class StatusChangeNotifyTest(unittest.TestCase):
    def test_neutral_51job_status_is_opt_in(self):
        self.assertFalse(Settings().engine.monitor.notify.status_change)
        config = Settings.model_validate({'engine': {'monitor': {'notify': {'status_change': True}}}})
        self.assertTrue(config.engine.monitor.for_platform('51job').notify.status_change)


if __name__ == '__main__':
    unittest.main()


class MonitorOutsideHoursTest(unittest.TestCase):
    def test_outside_hours_skips_session_check_and_fetch(self):
        import os
        from unittest.mock import patch
        from job_agent.browser.base import FakeBrowser
        from job_agent.monitor import Monitor
        from job_agent.store import Store
        calls = []

        class Source:
            platform = 'boss'
            def fetch(self, space, **kwargs):
                calls.append('fetch'); return []

        class Safety:
            def require(self, platform):
                calls.append('session')

        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'JOB_AGENT_HOME': home}):
            store = Store(); self.addCleanup(store.close)
            config = Settings()
            config.engine.monitor.allowed_hours = ('08:00', '24:00')
            with patch('job_agent.monitor.poller.time.time', return_value=at(3)):
                result = Monitor(FakeBrowser(), [Source()], store, config, safety=Safety(), limiter=object()).poll_once()
        self.assertEqual(calls, [])
        self.assertEqual(result['platforms']['boss']['status'], 'outside_hours')
        self.assertEqual(result['failed'], 0)
