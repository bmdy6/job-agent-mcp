import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from job_agent.config import Settings
from job_agent.config.rate import RatePolicy
from job_agent.domain.fit import FitPolicy
from job_agent.service.delivery_report import next_resume
from job_agent.service.read_tools import setup_checks

TZ = ZoneInfo('Asia/Shanghai')


def _ts(hour: int, minute: int) -> float:
    return datetime(2026, 12, 17, hour, minute, tzinfo=TZ).timestamp()


class GoldenHoursTests(unittest.TestCase):
    def test_empty_allowed_windows_falls_back_to_allowed_hours(self):
        policy = RatePolicy(allowed_hours=('09:00', '21:00'))
        self.assertTrue(policy.allowed(_ts(12, 30)))
        self.assertFalse(policy.allowed(_ts(21, 30)))

    def test_multiple_golden_windows_skip_lunch_and_dinner(self):
        policy = RatePolicy(
            allowed_windows=[('09:30', '11:30'), ('14:00', '17:30'), ('19:30', '21:00')],
        )
        self.assertFalse(policy.allowed(_ts(9, 15)))
        self.assertTrue(policy.allowed(_ts(10, 0)))
        self.assertFalse(policy.allowed(_ts(12, 30)))
        self.assertTrue(policy.allowed(_ts(15, 0)))
        self.assertFalse(policy.allowed(_ts(18, 0)))
        self.assertTrue(policy.allowed(_ts(20, 0)))

    def test_invalid_window_rejected(self):
        for bad in [[('25:00', '26:00')], [('10:00', '10:00')], [('9:00', '10:00')]]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    RatePolicy(allowed_windows=bad)

    def test_next_resume_advances_past_lunch_to_afternoon_golden_window(self):
        cfg = Settings()
        cfg.engine.platforms['boss'].greeting_max_length = 200
        cfg.engine.platforms['boss'].enabled = True
        cfg.engine.platforms['boss'].rate = RatePolicy(
            allowed_windows=[('09:30', '11:30'), ('14:00', '17:30')],
        ).model_dump()
        now = datetime(2026, 12, 17, 12, 10, tzinfo=TZ)
        resume_iso = next_resume(cfg, {'boss': {'pending': 2, 'reasons': {'outside_hours': 2}}}, now)
        self.assertIsNotNone(resume_iso)
        self.assertTrue(resume_iso.startswith('2026-12-17T14:00:00'))

    def test_monitor_policy_clears_delivery_allowed_windows(self):
        delivery_policy = RatePolicy(
            allowed_hours=('09:00', '21:00'),
            allowed_windows=[('09:30', '12:00'), ('14:00', '16:00')],
        )
        # Lunch trough is blocked for delivery...
        self.assertFalse(delivery_policy.allowed(_ts(13, 0)))
        # ...but monitor poller clears allowed_windows and uses monitor allowed_hours.
        monitor_policy = delivery_policy.model_copy(
            update={'allowed_hours': ('08:00', '24:00'), 'allowed_windows': [], 'daily_limit': None}
        )
        self.assertTrue(monitor_policy.allowed(_ts(13, 0)))
        self.assertTrue(monitor_policy.allowed(_ts(22, 30)))


class FitSyncSetupCheckTests(unittest.TestCase):
    def _run_checks(self, cfg: Settings):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, 'JOB_AGENT_HOME': tmp, 'JOB_AGENT_TESTING': '1'}
            with patch.dict(os.environ, env, clear=True), \
                 patch('job_agent.service.read_tools.load_config', return_value=cfg):
                return setup_checks(live_probe=False)

    def test_fit_sync_absent_when_matching(self):
        cfg = Settings()
        fit = FitPolicy(allowed_cities=['苏州', '上海'], require_weekends=False, exclude_from_years=None)
        cfg.collect.filters.fit = fit
        cfg.engine.fit = fit.model_copy()
        checks = self._run_checks(cfg)
        self.assertNotIn('fit_sync', checks)

    def test_fit_sync_warns_on_drift(self):
        cfg = Settings()
        cfg.collect.filters.fit = FitPolicy(allowed_cities=['苏州', '上海'], require_weekends=False)
        cfg.engine.fit = FitPolicy(allowed_cities=['苏州'], require_weekends=True, exclude_from_years=5)
        checks = self._run_checks(cfg)
        self.assertFalse(checks['fit_sync']['ok'])
        self.assertEqual(len(checks['fit_sync']['warnings']), 3)


if __name__ == '__main__':
    unittest.main()
