from datetime import datetime
from zoneinfo import ZoneInfo
import unittest

from job_agent.config import Settings
from job_agent.config.calendar import delivery_policy, effective_limit
from job_agent.service.daily_schedule import active


def stamp(day, hour=12):
    return datetime(2026, 11, day, hour, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()


class CalendarTests(unittest.TestCase):
    def test_explicit_null_and_zero_override_platform_defaults_after_roundtrip(self):
        for platform in Settings().engine.platforms:
            for limit in (None, 0):
                with self.subTest(platform=platform, limit=limit):
                    cfg = Settings(engine={'platforms': {platform: {'daily_limit': limit}}})
                    restored = Settings.model_validate(cfg.model_dump())
                    for current in (cfg, restored):
                        self.assertEqual(current.engine.platforms[platform].daily_limit, limit)
                        self.assertEqual(effective_limit(current.engine, platform, stamp(29)), limit)
                        self.assertEqual(delivery_policy(current.engine, platform, stamp(29)).daily_limit, limit)

    def test_explicit_zero_rate_cap_still_blocks_unlimited_platform_after_roundtrip(self):
        cfg = Settings(engine={'platforms': {'nowcoder': {
            'daily_limit': None, 'rate': {'daily_limit': 0}}}})
        for current in (cfg, Settings.model_validate(cfg.model_dump())):
            self.assertIsNone(current.engine.platforms['nowcoder'].daily_limit)
            self.assertEqual(effective_limit(current.engine, 'nowcoder', stamp(29)), 0)
            self.assertEqual(delivery_policy(current.engine, 'nowcoder', stamp(29)).daily_limit, 0)

    def test_unlimited_daily_quota_still_honors_explicit_calendar_and_rate_caps(self):
        cfg = Settings(engine={'platforms': {'boss': {'daily_limit': None}}})
        self.assertIsNone(effective_limit(cfg.engine, 'boss', stamp(29)))
        self.assertIsNone(delivery_policy(cfg.engine, 'boss', stamp(29)).daily_limit)
        cfg.engine.day_limits = {'sun': 0}
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(29)), 0)
        cfg.engine.day_limits = {}
        cfg.engine.platforms['boss'].rate.daily_limit = 3
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(29)), 3)

    def test_unlimited_daily_quota_planning_execution_and_reporting(self):
        import tempfile
        import os
        from pathlib import Path
        from unittest.mock import patch
        from job_agent.store import SQLiteDeliveryStore
        from job_agent.engine.models import Job, Status
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.engine.adapters import FakeAdapter
        from job_agent.engine.preflight import FakePreflight
        from job_agent.engine.spaces import FakeTaskSpaces
        from job_agent.service.settings import today
        from job_agent.store.reporting import daily_trends
        cfg = Settings(engine={'platforms': {'boss': {
            'daily_limit': None, 'enabled': True, 'greeting': '你好',
            'greeting_max_length': 100, 'attachment_name': 'resume',
            'interval_seconds': 0, 'rate': {'interval_seconds': [0, 0]}}}})
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            with SQLiteDeliveryStore(Path(home)/'jobs.sqlite3') as db:
                engine = DeliveryEngine(db, cfg.engine, {'boss': FakeAdapter()}, FakePreflight(), FakeTaskSpaces(),
                                        clock=lambda: stamp(29), sleep=lambda _: None)
                engine.enqueue([Job('boss', str(i), 'https://example.invalid/'+str(i)) for i in range(3)])
                self.assertEqual(len(db.daily_candidates(cfg.engine, cutoff=100, clock=stamp(29))), 3)
                self.assertEqual(len(db.daily_candidates(cfg.engine, cutoff=100, clock=stamp(29), max_per_platform=1)), 1)
                engine.run()
                self.assertEqual(sum(r.status == Status.SENT for r in db.records()), 3)
                self.assertIsNone(today(cfg)['platforms']['boss']['remaining'])
                rows = daily_trends(db.connection, cfg)['rows']
                self.assertTrue(rows)
                self.assertTrue(all(r['quota_limit'] is None and r['quota_remaining'] is None for r in rows if r['platform']=='boss'))
                from job_agent.store.followup import candidates
                cfg.followup.enabled = True
                self.assertIsInstance(candidates(db, cfg, clock=stamp(29)), list)

    def config(self, **rules):
        return Settings(engine={**rules, 'platforms': {'boss': {
            'daily_limit': 10, 'enabled': True, 'greeting_max_length': 100,
            'day_limits': {'sun': 4}, 'day_allowed_hours': {'sun': ['14:00', '16:00']}}}},
            daily={'collect_enabled': False})

    def test_weekday_legacy_and_platform_override_minimum(self):
        cfg = self.config(day_limits={'fri': 8, 'sat': 3, 'sun': 2}, weekend_daily_limit=1)
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(27)), 8)
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(28)), 1)
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(29)), 1)
        cfg.engine.weekend_daily_limit = None
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(29)), 4)
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(30)), 10)
        cfg.engine.day_limits = {'mon': 0}
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(30)), 0)

    def test_rate_limit_cannot_raise_platform_or_calendar_cap(self):
        cfg = self.config(day_limits={'sat': 2})
        cfg.engine.platforms['boss'].rate.daily_limit = 100
        self.assertEqual(delivery_policy(cfg.engine, 'boss', stamp(28)).daily_limit, 2)
        cfg.engine.platforms['boss'].rate.daily_limit = 1
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(28)), 1)

    def test_hours_platform_override_and_scheduler(self):
        cfg = self.config(day_allowed_hours={'sat': ['10:00', '11:00'], 'sun': ['09:00', '10:00']})
        self.assertFalse(active(cfg, stamp(28, 12)))
        self.assertTrue(active(cfg, stamp(28, 10)))
        self.assertFalse(active(cfg, stamp(29, 9)))
        self.assertTrue(active(cfg, stamp(29, 14)))
        self.assertEqual(delivery_policy(cfg.engine, 'boss', stamp(30)).allowed_hours, ('09:00', '21:00'))

    def test_engine_timezone_selects_day_and_invalid_rules_rejected(self):
        cfg = self.config(day_limits={'sat': 2})
        cfg.engine.timezone = 'UTC'
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(28, 1)), 10)
        for rules in ({'day_limits': {'Saturday': 2}}, {'day_limits': {'sat': -1}},
                      {'day_limits': {'sat': True}}, {'day_allowed_hours': {'sat': ['25:00', '26:00']}},
                      {'day_allowed_hours': {'sat': ['09:00', '09:00']}}):
            with self.subTest(rules=rules), self.assertRaises(ValueError): self.config(**rules)

    def test_policy_handles_existing_validate_assignment_rate_migration(self):
        cfg = self.config(day_limits={'sat': 2})
        cfg.engine.platforms['boss'].daily_limit = 5
        self.assertEqual(effective_limit(cfg.engine, 'boss', stamp(28)), 2)
        self.assertEqual(delivery_policy(cfg.engine, 'boss', stamp(28)).daily_limit, 2)

    def test_shared_rule_gates_queue_planning_and_execution(self):
        import tempfile
        from pathlib import Path
        from job_agent.store import SQLiteDeliveryStore
        from job_agent.engine.models import Job, Status, Reason
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.engine.adapters import FakeAdapter
        from job_agent.engine.preflight import FakePreflight
        from job_agent.engine.spaces import FakeTaskSpaces
        cfg = self.config(day_limits={'sat': 1})
        cfg.engine.platforms['boss'].interval_seconds = 0
        with tempfile.TemporaryDirectory() as home:
            with SQLiteDeliveryStore(Path(home)/'queue.sqlite3') as db:
                adapter = FakeAdapter()
                engine = DeliveryEngine(db, cfg.engine, {'boss': adapter}, FakePreflight(), FakeTaskSpaces(),
                                        clock=lambda: stamp(28), sleep=lambda _: None)
                engine.enqueue([Job('boss', str(i), 'https://example.invalid/'+str(i)) for i in range(2)])
                self.assertEqual(len(db.daily_candidates(cfg.engine, cutoff=100, clock=stamp(28))), 1)
                engine.run()
                records = db.records()
                self.assertEqual(sum(r.status == Status.SENT for r in records), 1)
                self.assertEqual(sum(r.reason == Reason.DAILY_LIMIT for r in records), 1)
