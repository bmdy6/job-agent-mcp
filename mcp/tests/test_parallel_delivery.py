"""Offline cross-platform dispatch against real SQLite and the real queue."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.engine.adapters import FakeAdapter
from job_agent.engine.models import Job, Status, Reason
from job_agent.service.deliver import confirm
from job_agent.store import SQLiteDeliveryStore


class OfflineLiveAdapter(FakeAdapter):
    """Synthetic page with the registered-adapter contract; no website calls."""
    def __init__(self, browser):
        super().__init__()
        self.browser = browser

    def open_job(self, job, task_space):
        self.job = job
        self.page = self.browser.space(task_space).new_page()

    def close(self):
        if getattr(self, 'page', None):
            self.page.close()
        super().close()


class ParallelDeliveryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Settings(engine={'platforms': {
            p: {'enabled': True, 'greeting': p, 'greeting_max_length': 20,
                'interval_seconds': 0, 'daily_limit': 100} for p in ('boss', '51job')}})
        self.db = SQLiteDeliveryStore(self.home/'dry.sqlite3')
        self.addCleanup(self.db.close)

    def batch(self, n=1):
        jobs = [Job(p, str(i), f'https://example.test/{p}/{i}')
                for p in ('boss', '51job') for i in range(n)]
        for job in jobs:
            self.db.upsert_job(platform=job.platform, platform_job_id=job.job_id,
                               url=job.url, company=f'{job.platform}-{job.job_id}')
        return self.db.create_batch(jobs, {p: s.greeting for p, s in self.cfg.engine.platforms.items()},
                                    '', self.cfg.engine.model_dump())

    def test_config_bounds_and_settings_write(self):
        from job_agent.service.settings import update_settings
        self.assertEqual(Settings().delivery.max_parallel_platforms, 1)
        result = update_settings({'delivery.max_parallel_platforms': 3}, confirm=True)
        self.assertTrue(result['applied'])
        for value in (0, 7, True, 1.5, '2'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Settings(delivery={'max_parallel_platforms': value})
        with self.assertRaisesRegex(ValueError, 'spaces must be separate'):
            Settings(delivery={'max_parallel_platforms': 2},
                     collect={'task_space_name': 'job-agent 投递-boss'})

    def test_parallel_fast_platform_finishes_while_slow_platform_waits(self):
        self.cfg.delivery.max_parallel_platforms = 2
        token = self.batch()
        fast_done = threading.Event()
        opened = []
        original = FakeAdapter.send_greeting

        def open_job(adapter, job, space):
            adapter.platform = job.platform
            opened.append((job.platform, space, threading.get_ident(), adapter))

        def send(adapter, text):
            if adapter.platform == '51job':
                self.assertTrue(fast_done.wait(2), 'slow platform blocked BOSS')
            original(adapter, text)
            if adapter.platform == 'boss':
                fast_done.set()

        with patch.object(FakeAdapter, 'open_job', open_job), patch.object(FakeAdapter, 'send_greeting', send):
            confirm(self.db, self.cfg, token)
        self.assertEqual({r.status for r in self.db.records()}, {Status.SENT})
        self.assertEqual({space for _, space, _, _ in opened},
                         {'job-agent 投递-boss', 'job-agent 投递-51job'})
        self.assertEqual(len({thread for _, _, thread, _ in opened}), 2)
        self.assertEqual(len({id(adapter) for _, _, _, adapter in opened}), 2)

    def test_one_preserves_serial_thread_space_and_job_order(self):
        token = self.batch(3)
        events = []
        main = threading.get_ident()

        def opened(adapter, job, space):
            adapter.job = job
            events.append(('open', job, space, threading.get_ident()))

        def closed(adapter):
            events.append(('close', adapter.job, 'job-agent 投递', threading.get_ident()))

        with patch.object(FakeAdapter, 'open_job', opened), patch.object(FakeAdapter, 'close', closed):
            confirm(self.db, self.cfg, token)
        self.assertEqual(len(events), 12)
        for start, end in zip(events[::2], events[1::2]):
            self.assertEqual(start[0], 'open')
            self.assertEqual(end[0], 'close')
            self.assertEqual(start[1:], end[1:])
            self.assertEqual(start[2:], ('job-agent 投递', main))
        self.assertEqual({r.status for r in self.db.records()}, {Status.SENT})

    def failure(self, code, *, effect=False):
        from job_agent.browser.base import BrowserError
        self.cfg.delivery.max_parallel_platforms = 2
        self.cfg.engine.stop_on_unverified = True
        token = self.batch(3)
        calls = []

        def opened(adapter, job, space):
            adapter.platform = job.platform
            if job.platform == '51job' and not effect:
                error = BrowserError('synthetic precheck failure')
                error.code = code
                raise error

        def send(adapter, text):
            calls.append(adapter.platform)
            if adapter.platform == '51job':
                error = BrowserError('synthetic effect failure')
                error.code = code
                raise error

        with patch.object(FakeAdapter, 'open_job', opened), patch.object(FakeAdapter, 'send_greeting', send):
            text = confirm(self.db, self.cfg, token)
        fast = [r for r in self.db.records() if r.job.platform == 'boss']
        slow = [r for r in self.db.records() if r.job.platform == '51job']
        self.assertEqual([r.status for r in fast], [Status.SENT]*3)
        self.assertEqual(slow[0].reason.value, 'effect_error' if code == 'page_timeout' else code)
        self.assertEqual(slow[0].status, Status.UNVERIFIED if effect else Status.FAILED)
        self.assertEqual([r.status for r in slow[1:]], [Status.PENDING]*2)
        self.assertEqual(calls.count('51job'), int(effect))
        self.assertIn('BOSS', text)
        with self.assertRaisesRegex(ValueError, 'already confirmed'):
            confirm(self.db, self.cfg, token)

    def test_risk_control_isolated_before_effect(self):
        self.failure('risk_control')
        self.assertIn('51job', self.db.paused_platforms())

    def test_login_failure_isolated_before_effect(self):
        self.failure('login_required')

    def test_task_space_failure_isolated_before_effect(self):
        self.failure('task_space')

    def test_risk_after_effect_preserves_unverified_and_stops_own_platform(self):
        self.failure('risk_control', effect=True)

    def test_timeout_after_effect_is_unverified_and_never_retried(self):
        self.failure('page_timeout', effect=True)

    def test_concurrent_sqlite_writes_use_worker_connections_and_no_duplicates(self):
        from job_agent.service.parallel_delivery import _WorkerStore
        self.cfg.delivery.max_parallel_platforms = 2
        token = self.batch(20)
        barrier = threading.Barrier(2)
        connections = []
        original = _WorkerStore.__init__
        sent = []

        def init(owned, *args, **kwargs):
            original(owned, *args, **kwargs)
            connections.append((threading.get_ident(), owned.connection))

        def opened(adapter, job, space):
            adapter.job = job

        def send(adapter, text):
            barrier.wait(3)
            # The coordinator's global queue lock remains held throughout I/O.
            with self.assertRaisesRegex(RuntimeError, 'already running'):
                with self.db.exclusive():
                    pass
            sent.append(adapter.job)

        with patch.object(_WorkerStore, '__init__', init), \
             patch.object(FakeAdapter, 'open_job', opened), patch.object(FakeAdapter, 'send_greeting', send):
            confirm(self.db, self.cfg, token)
        self.assertEqual(len(connections), 2)
        self.assertEqual(len({id(conn) for _, conn in connections}), 2)
        self.assertNotIn(threading.get_ident(), {tid for tid, _ in connections})
        self.assertEqual(len(sent), 40)
        self.assertEqual(len(set(sent)), 40)
        self.assertEqual({r.status for r in self.db.records()}, {Status.SENT})
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM delivery_attempts').fetchone()[0], 40)
        self.assertEqual(self.db.connection.execute("SELECT COUNT(*) FROM deliveries WHERE status='sent'").fetchone()[0], 40)
        self.assertEqual(self.db.connection.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        from job_agent.service.deliver import preview
        with self.assertRaisesRegex(ValueError, 'already attempted'):
            preview(self.db, self.cfg, job_ids=[1])

    def test_cooperative_stop_finishes_inflight_and_leaves_unclaimed_pending(self):
        self.cfg.delivery.max_parallel_platforms = 2
        token = self.batch(4)
        barrier = threading.Barrier(2)
        stopped = threading.Event()

        def send(adapter, text):
            barrier.wait(3)
            stopped.set()

        with patch.object(FakeAdapter, 'send_greeting', send):
            confirm(self.db, self.cfg, token, should_stop=stopped.is_set)
        records = self.db.records()
        self.assertEqual(sum(r.status == Status.SENT for r in records), 2)
        self.assertEqual(sum(r.status == Status.PENDING for r in records), 6)
        self.assertEqual(self.db.get_batch(token)['status'], 'confirmed')
        with self.db.exclusive():
            pass

    def test_worker_count_is_bounded_across_three_platforms(self):
        from job_agent.config.engine import PlatformSettings
        self.cfg.delivery.max_parallel_platforms = 2
        self.cfg.engine.platforms['liepin'] = PlatformSettings(enabled=True, greeting='liepin',
            greeting_max_length=20, interval_seconds=0, daily_limit=100)
        jobs = [Job(p, str(i), f'https://example.test/{p}/{i}')
                for p in ('boss', '51job', 'liepin') for i in range(3)]
        for job in jobs:
            self.db.upsert_job(platform=job.platform, platform_job_id=job.job_id,
                               url=job.url, company=f'{job.platform}-{job.job_id}')
        token = self.db.create_batch(jobs, {p: s.greeting for p, s in self.cfg.engine.platforms.items()},
                                    '', self.cfg.engine.model_dump())
        lock = threading.Lock()
        entered = threading.Barrier(2)
        active = set()
        maximum = [0]
        starts = []

        def opened(adapter, job, space):
            adapter.job = job
            with lock:
                self.assertNotIn(job.platform, active)
                active.add(job.platform)
                maximum[0] = max(maximum[0], len(active))
                starts.append(job)
                first_pair = len(starts) <= 2
            if first_pair:
                entered.wait(3)

        def closed(adapter):
            with lock:
                active.remove(adapter.job.platform)

        with patch.object(FakeAdapter, 'open_job', opened), patch.object(FakeAdapter, 'close', closed):
            confirm(self.db, self.cfg, token)
        self.assertEqual(maximum[0], 2)
        self.assertEqual(len(starts), 9)
        self.assertEqual({r.status for r in self.db.records()}, {Status.SENT})

    def test_same_identity_across_platforms_is_reserved_before_effect(self):
        self.cfg.delivery.max_parallel_platforms = 2
        token = self.batch()
        self.db.connection.execute("UPDATE jobs SET company='Same Company',title='Same Role'")
        ready = threading.Barrier(2)

        def applied(adapter):
            ready.wait(3)
            return False

        with patch.object(FakeAdapter, 'check_applied', applied):
            confirm(self.db, self.cfg, token)
        records = self.db.records()
        self.assertEqual(sum(r.status == Status.SENT for r in records), 1)
        self.assertEqual(sum(r.status == Status.SKIPPED and r.reason == Reason.COOLDOWN for r in records), 1)


class ParallelLivePolicyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.patches = []
        self.patch(patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1'))
        self.cfg = Settings(delivery={'max_parallel_platforms': 2},
            daily={'enabled': True, 'deliver_enabled': True, 'collect_enabled': False},
            engine={'dry_run': False, 'live_send_enabled': True, 'platforms': {
                p: {'enabled': True, 'greeting': p, 'greeting_max_length': 20,
                    'attachment_name': p+'-resume', 'daily_limit': 100,
                    'rate': {'interval_seconds': [0, 0], 'hourly_limit': 100,
                             'rest_every': [100, 100], 'allowed_hours': ['00:00', '23:59']}}
                for p in ('boss', '51job')}})
        self.cfg.followup.enabled = False
        self.cfg.notify.enabled = False
        self.browsers = []
        self.owners = []
        self.patch(patch.dict('job_agent.platforms.registry.ADAPTERS',
                             {'boss': OfflineLiveAdapter, '51job': OfflineLiveAdapter}))
        self.patch(patch('job_agent.service.runtime.dependencies', side_effect=self.dependencies))
        self.patch(patch('job_agent.engine.queue.resume_block_reason', return_value=None))
        self.patch(patch('job_agent.service.daily.resume_block_reason', return_value=None))
        self.patch(patch('job_agent.platforms.hr.enrich_open_job'))
        self.patch(patch('job_agent.platforms.preflight.AdapterPreflight.attachment_matches', return_value=True))
        self.patch(patch('job_agent.service.safety.try_auto_resume_paused_platforms', return_value={}))
        self.patch(patch('job_agent.service.safety.PlatformSafety.require', lambda safety, p: self.require(safety, p)))
        # A deterministic clock also tests cooldown/lock retries without waiting.
        from job_agent.engine.queue import DeliveryEngine
        self.times = {}

        def engine(*args, **kwargs):
            at = [1800000000.0]
            self.times[kwargs.get('platform')] = at
            return DeliveryEngine(*args, **kwargs, clock=lambda: at[0],
                                  sleep=lambda seconds: at.__setitem__(0, at[0]+seconds))
        self.patch(patch('job_agent.service.deliver.DeliveryEngine', side_effect=engine))
        self.db = SQLiteDeliveryStore(self.home/'jobs.sqlite3', dry_run=False)
        self.addCleanup(self.db.close)

    def patch(self, value):
        result = value.start()
        self.addCleanup(value.stop)
        return result

    def require(self, safety, platform):
        from job_agent.browser.platform_lock import platform_lock, PlatformBusy
        # Even preflight must execute inside the existing automation lock.
        with self.assertRaises(PlatformBusy), platform_lock(platform):
            pass
        safety.repo.db.execute('SELECT 1').fetchone()
        self.owners.append((platform, threading.get_ident(), safety.repo.db))

    def dependencies(self, settings, **kwargs):
        from job_agent.browser.base import FakeBrowser
        from job_agent.engine.spaces import TaskSpaces
        from job_agent.platforms.preflight import AdapterPreflight
        browser = FakeBrowser()
        self.browsers.append(browser)
        adapters = {p: OfflineLiveAdapter(browser) for p in ('boss', '51job')}
        return adapters, AdapterPreflight(browser, adapters), TaskSpaces(browser)

    def jobs(self, count=1):
        for platform in ('boss', '51job'):
            for i in range(count):
                self.db.upsert_job(platform=platform, platform_job_id=str(i),
                    url=f'https://example.test/{platform}/{i}', company=f'{platform}-{i}', title='工程师')

    def manual(self):
        from job_agent.service.deliver import preview
        # One attachment-compatible manual batch can still contain two platforms.
        for p in ('boss', '51job'):
            self.cfg.engine.platforms[p].attachment_name = ''
        self.cfg = Settings.model_validate(self.cfg.model_dump())
        import json
        token = json.loads(preview(self.db, self.cfg))['token']
        confirm(self.db, self.cfg, token)
        return self.db.records()

    def test_daily_different_attachments_overlap_and_checkpoint_all_results(self):
        from job_agent.service.daily import daily_once
        self.jobs(2)
        barrier = threading.Barrier(2)
        fast = threading.Event()

        def send(adapter, text):
            barrier.wait(3)
            if adapter.job.platform == '51job':
                self.assertTrue(fast.wait(3))
            else:
                fast.set()

        with patch.object(OfflineLiveAdapter, 'send_greeting', send):
            result = daily_once(config=self.cfg)
        self.assertEqual(result['status'], 'completed', result.get('errors'))
        self.assertEqual(result['reason_code'], 'ok')
        self.assertEqual(result['delivery']['boss']['sent'], 2)
        self.assertEqual(result['delivery']['51job']['sent'], 2)
        self.assertEqual(len(self.browsers), 2)
        self.assertEqual({tuple(b.shut) for b in self.browsers},
            {('job-agent 投递-boss',), ('job-agent 投递-51job',)})
        self.assertEqual(len({id(conn) for _, _, conn in self.owners}), 2)
        self.assertEqual(len({tid for _, tid, _ in self.owners}), 2)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM operation_rate').fetchone()[0], 4)

    def test_daily_worker_setup_exception_isolated_and_aggregated(self):
        from job_agent.service.daily import daily_once
        self.jobs()

        def require(safety, platform):
            if platform == '51job':
                raise RuntimeError('synthetic preflight crash')

        with patch('job_agent.service.safety.PlatformSafety.require', require):
            result = daily_once(config=self.cfg)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['reason_code'], 'delivery_pending')
        self.assertEqual(result['delivery']['51job']['execution_error'], 'RuntimeError')
        self.assertEqual(result['delivery']['boss']['sent'], 1)
        self.assertEqual(result['delivery']['51job']['failed'], 1)
        self.assertEqual(result['delivery']['51job']['reasons'], {'precheck_error': 1})
        self.assertEqual(result['errors'][0]['platform'], '51job')

    def test_healthy_new_cohort_does_not_wait_for_other_platform_old(self):
        from job_agent.service.daily import daily_once
        self.cfg.daily.collect_enabled = True
        self.db.upsert_job(platform='51job', platform_job_id='old',
                           url='https://example.test/old', company='slow-old')
        fast_done = threading.Event()

        def collect(**kwargs):
            self.db.upsert_job(platform='boss', platform_job_id='new',
                               url='https://example.test/new', company='fast-new')
            return {'platforms': {}, 'failed': 0}

        def send(adapter, text):
            if adapter.job.platform == '51job':
                self.assertTrue(fast_done.wait(2), 'global old/new barrier blocked healthy platform')
            else:
                fast_done.set()

        with patch.object(OfflineLiveAdapter, 'send_greeting', send):
            result = daily_once(config=self.cfg, collect_fn=collect)
        self.assertEqual(result['delivery']['boss']['sent'], 1)
        self.assertEqual(result['delivery']['51job']['sent'], 1)

    def test_pending_old_job_blocks_only_own_new_jobs(self):
        from job_agent.service.daily import daily_once
        self.cfg.daily.collect_enabled = True
        self.cfg.engine.platforms['51job'].rate.hourly_limit = 1
        for key in ('old-a', 'old-b'):
            self.db.upsert_job(platform='51job', platform_job_id=key,
                               url='https://example.test/'+key, company=key)

        def collect(**kwargs):
            for p in ('boss', '51job'):
                self.db.upsert_job(platform=p, platform_job_id='new',
                                   url='https://example.test/'+p+'/new', company=p+'-new')
            return {'platforms': {}, 'failed': 0}

        result = daily_once(config=self.cfg, collect_fn=collect)
        self.assertEqual(result['delivery']['boss']['sent'], 1)
        records = {r.job.job_id: r for r in self.db.records() if r.job.platform == '51job'}
        self.assertEqual(records['old-a'].status, Status.SENT)
        self.assertEqual(records['old-b'].reason, Reason.HOURLY_LIMIT)
        self.assertEqual(records['new'].status, Status.PENDING)
        self.assertIsNone(records['new'].attempted_at)

    def test_historical_sent_and_interrupted_jobs_are_never_replayed(self):
        from datetime import datetime, timezone, timedelta
        from job_agent.service.daily import daily_once
        self.jobs()
        old = datetime.now(timezone.utc)-timedelta(days=60)
        sent = self.db.upsert_job(platform='51job', platform_job_id='sent-before-cooldown',
                                 url='https://example.test/sent-old', company='old-company', title='old-role')
        unknown = self.db.upsert_job(platform='51job', platform_job_id='interrupted-before-cooldown',
                                    url='https://example.test/unknown-old', company='unknown-company', title='unknown-role')
        self.db.record_delivery(sent, status='sent', created_at=old.isoformat())
        self.db.record_delivery(unknown, status='unverified', reason_code='interrupted', created_at=old.isoformat())
        attempts = []

        def send(adapter, text):
            attempts.append(adapter.job.job_id)

        with patch.object(OfflineLiveAdapter, 'send_greeting', send):
            result = daily_once(config=self.cfg)
        self.assertNotIn('sent-before-cooldown', attempts)
        self.assertNotIn('interrupted-before-cooldown', attempts)
        self.assertNotIn(unknown, result['selected'])
        self.assertEqual(result['delivery']['boss']['sent'], 1)

    def test_daily_risk_isolated_and_unknown_outcome_is_not_reselected(self):
        from job_agent.service.daily import daily_once
        from job_agent.browser.base import BrowserError
        self.jobs(2)

        def send(adapter, text):
            if adapter.job.platform == '51job':
                error = BrowserError('synthetic risk')
                error.code = 'risk_control'
                raise error

        with patch.object(OfflineLiveAdapter, 'send_greeting', send):
            result = daily_once(config=self.cfg)
        self.assertEqual(result['delivery']['boss']['sent'], 2)
        self.assertEqual(result['delivery']['51job']['unverified'], 1)
        self.assertEqual(result['delivery']['51job']['pending'], 1)
        self.assertEqual(result['delivery']['51job']['reasons']['risk_control'], 1)
        second = daily_once(config=self.cfg)
        self.assertEqual(second['selected'], [])
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM delivery_attempts').fetchone()[0], 3)

    def test_hourly_cap_is_per_platform_and_other_platform_finishes(self):
        self.jobs(2)
        self.cfg.engine.platforms['51job'].rate.hourly_limit = 1
        # Explicit preview selects all four rather than the default five cap.
        records = self.manual()
        self.assertEqual(sum(r.status == Status.SENT for r in records if r.job.platform == 'boss'), 2)
        slow = [r for r in records if r.job.platform == '51job']
        self.assertEqual([r.status for r in slow], [Status.SENT, Status.PENDING])
        self.assertEqual(slow[1].reason, Reason.HOURLY_LIMIT)

    def test_daily_cap_is_per_platform(self):
        self.jobs(2)
        self.cfg.engine.platforms['51job'].daily_limit = 1
        records = self.manual()
        self.assertEqual(sum(r.status == Status.SENT for r in records if r.job.platform == 'boss'), 2)
        self.assertEqual([r.reason for r in records if r.job.platform == '51job'], [Reason.NONE, Reason.DAILY_LIMIT])

    def test_outside_hours_stops_only_one_platform(self):
        self.jobs()
        self.cfg.engine.platforms['51job'].rate.allowed_hours = ('00:00', '00:01')
        records = self.manual()
        self.assertEqual([(r.status, r.reason) for r in records if r.job.platform == '51job'],
                         [(Status.PENDING, Reason.OUTSIDE_HOURS)])
        self.assertEqual([r.status for r in records if r.job.platform == 'boss'], [Status.SENT])

    def test_persisted_platform_interval_remains_enforced(self):
        self.jobs(2)
        self.cfg.engine.platforms['51job'].rate.interval_seconds = (30, 30)
        records = self.manual()
        self.assertEqual({r.status for r in records}, {Status.SENT})
        self.assertEqual(self.times['boss'][0], 1800000000)
        self.assertGreaterEqual(self.times['51job'][0], 1800000030)

    def test_platform_automation_lock_is_never_bypassed(self):
        from job_agent.browser.platform_lock import platform_lock
        self.jobs()
        with platform_lock('51job'):
            records = self.manual()
        self.assertEqual([(r.status, r.reason) for r in records if r.job.platform == '51job'],
                         [(Status.PENDING, Reason.PLATFORM_BUSY)])
        self.assertEqual([r.status for r in records if r.job.platform == 'boss'], [Status.SENT])

    def test_sigterm_joins_workers_releases_locks_and_saves_daily_counts(self):
        import json
        import subprocess
        import sys
        import textwrap
        code = textwrap.dedent('''
            import json, os, signal, sys, threading, time
            from unittest.mock import patch
            sys.path.insert(0, sys.argv[1])
            from test_parallel_delivery import ParallelLivePolicyTest, OfflineLiveAdapter
            from job_agent.service.daily import daily_once
            from job_agent.lifecycle import Terminated
            from job_agent.browser.platform_lock import platform_lock
            fixture = ParallelLivePolicyTest('test_persisted_platform_interval_remains_enforced')
            fixture.setUp()
            fixture.jobs(4)
            barrier = threading.Barrier(2)
            def send(adapter, text):
                barrier.wait(3)
                if adapter.job.platform == 'boss':
                    os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(.1)
            try:
                with patch.object(OfflineLiveAdapter, 'send_greeting', send):
                    try:
                        daily_once(config=fixture.cfg)
                    except Terminated:
                        pass
                    else:
                        raise AssertionError('SIGTERM was not propagated')
                report = fixture.db.latest_run('daily')
                assert report['status'] == 'terminated', report
                assert report['reason_code'] == 'terminated', report
                assert sum(v['sent'] for v in report['delivery'].values()) == 2, report
                assert sum(v['pending'] for v in report['delivery'].values()) == 6, report
                assert len(report['delivery_items']) == 8, report
                with fixture.db.exclusive(), platform_lock('boss'), platform_lock('51job'):
                    pass
                assert all(b.shut for b in fixture.browsers)
                print(json.dumps({'status': report['status'], 'sent': 2, 'pending': 6}))
            finally:
                fixture.doCleanups()
        ''')
        result = subprocess.run([sys.executable, '-c', code, str(Path(__file__).resolve().parent)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'status': 'terminated', 'sent': 2, 'pending': 6})


if __name__ == '__main__':
    unittest.main()
