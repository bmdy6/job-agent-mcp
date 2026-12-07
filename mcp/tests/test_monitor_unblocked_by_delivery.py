"""Offline regressions for platform ownership and independent monitor pacing."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from job_agent.browser.base import FakeBrowser
from job_agent.browser.platform_lock import PlatformBusy, platform_lock
from job_agent.collect.runner import Collector
from job_agent.config import Settings
from job_agent.config.collect import CollectSettings
from job_agent.config.rate import RatePolicy
from job_agent.engine.models import Job, Status, Reason
from job_agent.engine.queue import DeliveryEngine
from job_agent.engine.rate import RateDeferred, RateLimiter
from job_agent.engine.spaces import TaskSpaces
from job_agent.platforms.boss.apply import BossAdapter
from job_agent.platforms.preflight import AdapterPreflight
from job_agent.platforms.zhilian.apply import ZhilianAdapter
from job_agent.store import SQLiteDeliveryStore
from job_agent.store.automation import AutomationRepository
from job_agent.store.collection import CollectionRepository


class MonitorUnblockedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=temp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        self.store = SQLiteDeliveryStore(self.home / 'jobs.sqlite3', dry_run=False)
        self.addCleanup(self.store.close)
        self.now = 1800000000.0

    def assert_free(self, platform):
        with platform_lock(platform):
            pass

    def assert_owned(self, platform):
        with self.assertRaises(PlatformBusy):
            with platform_lock(platform):
                pass

    def run_delivery(self, platforms):
        cfg = Settings(engine={'dry_run': False, 'live_send_enabled': True,
            'timezone': 'UTC', 'platforms': {p: {'enabled': True,
                'greeting': '你好', 'greeting_max_length': 200 if p == 'zhilian' else 500, 'daily_limit': 10,
                'rate': {'interval_seconds': [30, 30], 'hourly_limit': 20,
                         'allowed_hours': ['00:00', '23:59'], 'timezone': 'UTC'}}
                for p in set(platforms)}}).engine
        jobs = []
        for i, platform in enumerate(platforms):
            key = str(i)
            url = 'https://example.invalid/' + key
            self.store.upsert_job(platform=platform, platform_job_id=key, url=url,
                                  company='公司' + key, title='岗位')
            jobs.append(Job(platform, key, url))
        token = self.store.create_batch(jobs, {p: '你好' for p in platforms}, '', cfg.model_dump())
        with patch('job_agent.store.delivery.time.time', return_value=self.now):
            self.store.confirm_batch(token, config=cfg.model_dump())
        browser = FakeBrowser()
        adapters = {p: (BossAdapter if p == 'boss' else ZhilianAdapter)(browser, {})
                    for p in platforms}
        delivered, sleeps = [], []
        def sleep(seconds):
            for platform in set(platforms):
                self.assert_free(platform)
            sleeps.append(tuple(delivered))
            self.now += seconds
        def deliver(job, *args):
            self.assert_owned(job.platform)
            if job.platform == 'boss' and 'zhilian' in delivered:
                self.assert_free('zhilian')
            delivered.append(job.platform)
            self.store.update(job, Status.UNVERIFIED, Reason.INTERRUPTED, self.now)
            self.store.update(job, Status.SENT, Reason.NONE)
        safety = SimpleNamespace(require=lambda platform: self.assert_owned(platform))
        engine = DeliveryEngine(self.store, cfg, adapters, AdapterPreflight(browser, adapters),
                                TaskSpaces(browser), safety=safety, clock=lambda: self.now,
                                sleep=sleep, seed=0)
        # Concrete dependencies satisfy live validation; the send boundary is replaced.
        with patch('job_agent.engine.freshness.check', return_value=True), \
                patch.object(engine, '_deliver', side_effect=deliver):
            records = engine.run(batch_token=token)
        self.assertTrue(all(r.status == Status.SENT for r in records))
        self.assertTrue(sleeps)
        self.assertEqual(len(delivered), len(platforms))
        return delivered, sleeps

    def test_delivery_releases_lock_during_cooldown(self):
        delivered, sleeps = self.run_delivery(['boss', 'boss'])
        self.assertEqual(delivered, ['boss', 'boss'])
        self.assertTrue(all(len(done) == 1 for done in sleeps))
        self.assertGreaterEqual(self.now, 1800000030.0)

    def test_finished_delivery_platform_is_free_while_other_continues(self):
        delivered, sleeps = self.run_delivery(['zhilian', 'boss', 'boss'])
        self.assertEqual(delivered.count('zhilian'), 1)
        self.assertTrue(any('zhilian' in done and done.count('boss') == 1 for done in sleeps))

    def test_monitor_pacing_is_independent_and_other_guards_remain(self):
        repo = AutomationRepository(self.store)
        limiter = RateLimiter(repo, clock=lambda: self.now)
        policy = RatePolicy(interval_seconds=(30, 30), allowed_hours=('00:00', '23:59'),
                            timezone='UTC')
        limiter.acquire('boss', 'delivery', policy, block=False)
        delivery_state = repo.state('boss', 'pacing')
        limiter.acquire('boss', 'monitor', policy, block=False)
        self.assertEqual(repo.state('boss', 'pacing'), delivery_state)
        self.assertEqual(repo.state('boss', 'monitor_pacing')['due'], self.now + 30)
        for scope in ('collect', 'delivery', 'monitor'):
            with self.subTest(scope=scope), self.assertRaises(RateDeferred) as caught:
                limiter.acquire('boss', scope, policy, block=False)
            self.assertEqual(caught.exception.code, 'cooldown')
        self.now += 30
        limiter.acquire('boss', 'collect', policy, block=False)
        with self.assertRaises(RateDeferred) as caught:
            limiter.acquire('boss', 'delivery', policy, block=False)
        self.assertEqual(caught.exception.code, 'cooldown')
        for expected, guarded in (
                ('outside_hours', policy.model_copy(update={'allowed_hours': ('00:00', '00:01')})),
                ('hourly_limit', policy.model_copy(update={'hourly_limit': 1}))):
            with self.subTest(guard=expected), self.assertRaises(RateDeferred) as caught:
                limiter.acquire('boss', 'monitor', guarded, block=False)
            self.assertEqual(caught.exception.code, expected)
        repo.pause('boss')
        with self.assertRaises(RateDeferred) as caught:
            limiter.acquire('boss', 'monitor', policy, block=False)
        self.assertEqual(caught.exception.code, 'risk_control')

    def test_collector_releases_finished_platform_while_other_collects(self):
        cfg = CollectSettings(platforms={'zhilian': {'enabled': True}, 'boss': {'enabled': True}})
        sources = [SimpleNamespace(platform=p) for p in ('zhilian', 'boss')]
        collector = Collector(FakeBrowser(), sources, CollectionRepository(self.store), cfg)
        events = []
        def platform(source, space, stats):
            self.assert_owned(source.platform)
            yield
            if source.platform == 'boss':
                self.assert_free('zhilian')
                self.assert_owned('boss')
                events.append('boss_continues')
                yield
        with patch.object(collector, '_platform', side_effect=platform), \
                patch.object(collector, '_visit'), patch.object(collector.random, 'shuffle'):
            result = collector.run()
        self.assertEqual(result['failed'], 0)
        self.assertEqual(events, ['boss_continues'])
        for source in sources:
            self.assert_free(source.platform)


if __name__ == '__main__':
    unittest.main()
