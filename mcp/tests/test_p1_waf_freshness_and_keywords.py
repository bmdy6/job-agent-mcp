"""Regression coverage for browser pacing, page ownership and recall queries."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from job_agent.config.collect import CollectSettings
from job_agent.config.engine import EngineSettings
from job_agent.config.rate import RatePolicy
from job_agent.collect.runner import Collector
from job_agent.browser.base import FakeBrowser
from job_agent.engine.models import Job, Status
from job_agent.engine.queue import DeliveryEngine
from job_agent.engine.rate import RateDeferred, RateLimiter
from job_agent.engine.spaces import TaskSpaces
from job_agent.platforms.availability import JobUnavailable
from job_agent.platforms.boss.apply import BossAdapter
from job_agent.platforms.preflight import AdapterPreflight
from job_agent.store import SQLiteDeliveryStore
from job_agent.store.automation import AutomationRepository
from job_agent.store.collection import CollectionRepository


class P1Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        self.store = SQLiteDeliveryStore(Path(tmp.name) / 'jobs.sqlite3', dry_run=False)
        self.addCleanup(self.store.close)
        self.now = 1795834800.0
        self.cfg = EngineSettings(dry_run=False, live_send_enabled=True,
            platforms={'boss': dict(enabled=True, greeting='你好', greeting_max_length=1000, daily_limit=2, interval_seconds=0)})
        self.job = Job('boss', '1', 'https://example.invalid/1')
        self.store.upsert_job(platform='boss', platform_job_id='1', url=self.job.url,
                              collected_at='2026-11-20T00:00:00+00:00')
        self.token = self.store.create_batch([self.job], {'boss': '你好'}, '', self.cfg.model_dump())
        self.store.confirm_batch(self.token, config=self.cfg.model_dump())
        browser = Mock()
        self.adapter = BossAdapter(browser, self.cfg.platforms['boss'])
        self.preflight = AdapterPreflight(browser, {'boss': self.adapter})
        self.engine = DeliveryEngine(self.store, self.cfg, {'boss': self.adapter}, self.preflight,
            TaskSpaces(browser), clock=lambda: self.now, safety=Mock())

    def test_hourly_limit_prevents_freshness_open(self):
        with patch.object(RateLimiter, 'peek', side_effect=RateDeferred('hourly_limit')), \
             patch.object(self.adapter, 'open_job') as opened, \
             patch.object(RateLimiter, 'acquire') as acquire:
            row = self.engine.run(batch_token=self.token)[0]
        opened.assert_not_called()
        acquire.assert_not_called()
        self.assertEqual(row.reason.value, 'hourly_limit')

    def test_cooldown_prevents_open_until_retry(self):
        repo = AutomationRepository(self.store)
        repo.set_state('boss', 'pacing', {'due': self.now + 100})
        def stop_after_wait(delay):
            self.now += delay
        with patch.object(self.adapter, 'open_job') as opened:
            self.engine.sleep = stop_after_wait
            self.engine.run(batch_token=self.token, should_stop=lambda: self.now >= 1795834802)
        opened.assert_not_called()

    def test_active_stale_page_is_reused_and_closed(self):
        self.adapter.page = Mock()
        page = self.adapter.page
        with patch.object(self.adapter, 'open_job') as opened, \
             patch.object(self.adapter, 'close') as closed, \
             patch.object(self.preflight, 'logged_in', return_value=True), \
             patch.object(self.adapter, 'check_applied', return_value=False), \
             patch.object(self.adapter, 'send_greeting'), \
             patch.object(self.adapter, 'confirm_receipt', return_value=True):
            row = self.engine.run(batch_token=self.token)[0]
        opened.assert_called_once()
        closed.assert_called_once()
        page.read_detail.assert_called_once()
        self.assertEqual(row.status, Status.SENT)

    def test_closed_stale_page_closes_without_quota(self):
        with patch.object(self.adapter, 'open_job', side_effect=JobUnavailable('closed')), \
             patch.object(self.adapter, 'close') as closed, \
             patch.object(RateLimiter, 'acquire') as acquire:
            row = self.engine.run(batch_token=self.token)[0]
        closed.assert_called_once()
        acquire.assert_not_called()
        self.assertEqual(row.reason.value, 'job_closed')

    def test_acquire_race_closes_kept_page(self):
        self.adapter.page = Mock()
        with patch.object(self.adapter, 'open_job'), \
             patch.object(self.adapter, 'close') as closed, \
             patch.object(RateLimiter, 'acquire', side_effect=RateDeferred('hourly_limit')):
            self.engine.run(batch_token=self.token)
        closed.assert_called_once()

    def test_peek_does_not_mutate_database_or_random_state(self):
        repo = AutomationRepository(self.store)
        limiter = RateLimiter(repo, clock=lambda: self.now, seed=1)
        policy = RatePolicy(interval_seconds=(90, 180))
        before = limiter.random.getstate()
        with self.assertRaises(RateDeferred) as caught:
            limiter.peek('boss', 'delivery', policy, history=[self.now - 1])
        self.assertEqual(caught.exception.code, 'cooldown')
        self.assertEqual(repo.state('boss', 'pacing'), {})
        self.assertEqual(repo.operations('boss', 'delivery'), [])
        self.assertEqual(before, limiter.random.getstate())
        with self.assertRaises(RateDeferred) as acquired:
            limiter.acquire('boss', 'delivery', policy, history=[self.now - 1], block=False)
        self.assertEqual(caught.exception.retry_at, acquired.exception.retry_at)

    def test_platform_keywords_drive_queries_and_cursors(self):
        names = ('nowcoder', 'boss', 'zhilian', '51job')
        settings = CollectSettings(keywords=['AI应用开发', 'Agent开发'], cities=['上海'],
            platforms={name: dict(enabled=True, daily_page_limit=10,
                **({'keywords': ['AI', 'Agent']} if name == 'nowcoder' else {})) for name in names})
        repo = CollectionRepository(self.store)
        collector = Collector(FakeBrowser(), [], repo, settings)
        for name in names:
            source = Mock(platform=name, spec=['platform', 'search'])
            source.search.return_value = []
            stats = dict(pages=0, jobs=0, new=0, refreshed=0, filtered=0, details=0, timeout_seconds=100)
            with patch.object(repo, 'begin_cycle', wraps=repo.begin_cycle) as begin:
                list(collector._platform(source, Mock(), stats))
            expected = ['AI', 'Agent'] if name == 'nowcoder' else settings.keywords
            self.assertEqual(begin.call_args.args[1], expected)
            self.assertEqual([call.args[1].keyword for call in source.search.call_args_list], expected)
        with self.assertRaises(ValueError):
            CollectSettings(platforms={'nowcoder': {'keywords': [' ']}})


if __name__ == '__main__':
    unittest.main()
