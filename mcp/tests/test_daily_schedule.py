"""Synthetic scheduler boundary checks; no browser, network or live credentials."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from zoneinfo import ZoneInfo
from datetime import datetime
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.service import daily, daily_schedule
from job_agent.store import Store
from job_agent.store.state import read_run


class ScheduleBoundaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Settings(daily={'enabled': True, 'collect_enabled': False})
        self.cfg.notify.enabled = False

    def report(self, status='interrupted'):
        value = dict(run_id='synthetic', status=status,
                     started_at=datetime.now().astimezone().isoformat())
        with Store(self.home/'jobs.sqlite3') as store:
            store.save_daily_report(value)
        return read_run('daily', self.home)

    def test_sleep_allows_independent_process_lock_without_report_write(self):
        before = self.report()
        def wait(*args, **kwargs):
            code = """import runpy, sys
from job_agent.config import job_agent_home
from job_agent.browser.platform_lock import platform_lock
exclusive = runpy.run_path(sys.argv[1])['exclusive']
with exclusive(job_agent_home()/'daily.lock'), platform_lock('boss'):
    pass
"""
            deploy = Path(__file__).resolve().parents[2]/'scripts/deploy.py'
            subprocess.run([sys.executable, '-c', code, str(deploy)], check=True, timeout=10)
            self.assertEqual(read_run('daily', self.home), before)
        with patch.object(daily, 'wait_until_active', side_effect=wait), patch.object(daily, 'active', return_value=True):
            self.assertEqual(daily.daily_once(config=self.cfg, scheduled=True)['status'], 'completed')

    def test_pause_and_completion_while_waiting_are_rechecked(self):
        for change in ('paused', 'completed'):
            with self.subTest(change=change):
                with Store(self.home/'jobs.sqlite3') as store:
                    from job_agent.service.automation import set_mode
                    set_mode(store, 'running')
                self.report()
                def wait(*args, **kwargs):
                    if change == 'completed':
                        self.report('completed')
                    else:
                        with Store(self.home/'jobs.sqlite3') as store:
                            set_mode(store, 'paused')
                with patch.object(daily, 'wait_until_active', side_effect=wait), patch.object(daily, '_daily_once') as work:
                    result = daily.daily_once(config=self.cfg, scheduled=True)
                work.assert_not_called()
                self.assertTrue(result.get('already_completed') if change == 'completed' else result['reason_code'] == 'automation_paused')

    def test_window_changed_at_lock_releases_before_waiting_again(self):
        calls = []
        def wait(*args, **kwargs):
            with daily.run_lock(self.home):
                calls.append('unlocked')
        with patch.object(daily, 'wait_until_active', side_effect=wait), patch.object(daily, 'active', side_effect=[False, True]):
            result = daily.daily_once(config=self.cfg, scheduled=True)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(calls, ['unlocked', 'unlocked'])

    def test_config_reloaded_after_wake_and_disabled_does_not_write_report(self):
        before = self.report()
        disabled = self.cfg.model_copy(deep=True)
        disabled.daily.enabled = False
        with patch.object(daily, 'load_config', side_effect=[self.cfg, disabled]), \
             patch.object(daily, 'wait_until_active'), patch.object(daily, '_daily_once') as work:
            result = daily.daily_once(scheduled=True)
        self.assertEqual(result['reason_code'], 'daily_disabled')
        self.assertEqual(read_run('daily', self.home), before)
        work.assert_not_called()

    def test_simultaneous_wakes_have_one_writer_and_completed_is_idempotent(self):
        barrier = threading.Barrier(2)
        started = threading.Event()
        release = threading.Event()
        outcomes = []
        def work(**kwargs):
            started.set()
            if not release.wait(5):
                raise AssertionError('writer release timed out')
            kwargs['result']['status'] = 'completed'
            return kwargs['result']
        def invoke():
            try:
                outcomes.append(daily.daily_once(config=self.cfg, scheduled=True))
            except daily.DailyAlreadyRunning:
                outcomes.append('busy')
                release.set()
            except BaseException as error:
                outcomes.append(error)
                release.set()
        with patch.object(daily, 'wait_until_active', side_effect=lambda *a, **k: barrier.wait(5)), \
             patch.object(daily, 'active', return_value=True), patch.object(daily, '_daily_once', side_effect=work) as dispatch:
            threads = [threading.Thread(target=invoke) for _ in range(2)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(10)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertTrue(started.is_set())
            self.assertEqual(dispatch.call_count, 1)
        self.assertIn('busy', outcomes)
        self.assertEqual(sum(isinstance(r, dict) and r['status'] == 'completed' for r in outcomes), 1)
        with patch.object(daily, 'wait_until_active'), patch.object(daily, '_daily_once') as dispatch:
            self.assertTrue(daily.daily_once(config=self.cfg, scheduled=True)['already_completed'])
        dispatch.assert_not_called()

    def test_wait_refreshes_config_and_lands_on_opening_boundary(self):
        clock = [datetime(2026, 11, 27, 8, 59, 47).timestamp()]
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        with patch.object(daily_schedule, 'policies', return_value=[]):
            daily_schedule.wait_until_active(self.cfg, clock=lambda: clock[0], sleep=sleep)
        self.assertEqual(sleeps, [13])
        disabled = self.cfg.model_copy(deep=True)
        disabled.daily.enabled = False
        with patch.object(daily_schedule, 'policies', return_value=[]):
            daily_schedule.wait_until_active(self.cfg, clock=lambda: clock[0]-60,
                                            sleep=lambda _: self.fail('disabled must not sleep'), reload=lambda: disabled)

    def test_wait_uses_calendar_overnight_and_dst_rules(self):
        cases = [
            ('UTC', datetime(2026, 11, 28, 8, 59, 47), ('10:00', '11:00'), datetime(2026, 11, 28, 10)),
            ('UTC', datetime(2026, 11, 27, 21, 59, 47), ('22:00', '02:00'), datetime(2026, 11, 27, 22)),
            ('America/New_York', datetime(2026, 3, 8, 1, 59, 47), ('03:00', '04:00'), datetime(2026, 3, 8, 3)),
            ('America/New_York', datetime(2026, 11, 1, 0, 59, 47), ('01:00', '02:00'), datetime(2026, 11, 1, 1)),
        ]
        for zone, start, hours, end in cases:
            with self.subTest(zone=zone, start=start):
                cfg = self.cfg.model_copy(deep=True)
                cfg.engine.timezone = 'UTC'
                platform = cfg.engine.platforms['boss']
                platform.greeting_max_length = 10
                platform.enabled = True
                platform.rate = {'timezone': zone}
                day = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')[start.weekday()]
                platform.day_allowed_hours = {day: hours}
                clock = [start.replace(tzinfo=ZoneInfo(zone)).timestamp()]
                daily_schedule.wait_until_active(cfg, clock=lambda: clock[0],
                                                sleep=lambda seconds: clock.__setitem__(0, clock[0]+seconds))
                self.assertEqual(clock[0], end.replace(tzinfo=ZoneInfo(zone)).timestamp())

    def test_authorization_revoked_during_wait_blocks_dispatch(self):
        from unittest.mock import Mock
        revoked = self.cfg.model_copy(deep=True)
        revoked.daily.deliver_enabled = True
        collect = Mock()
        with patch.object(daily, 'load_config', side_effect=[self.cfg, revoked]), \
             patch.object(daily, 'wait_until_active'), patch.object(daily, 'active', return_value=True):
            with self.assertRaisesRegex(ValueError, 'explicit live opt-in'):
                daily.daily_once(scheduled=True, collect_fn=collect)
        collect.assert_not_called()

    def test_wait_reloads_changed_window_each_poll(self):
        cfg = self.cfg.model_copy(deep=True)
        cfg.engine.platforms['boss'].rate = {'allowed_hours': ['08:00', '10:00'], 'timezone': 'UTC'}
        cfg.engine.platforms['boss'].greeting_max_length = 10
        cfg.engine.platforms['boss'].enabled = True
        clock = [datetime(2026, 11, 27, 8, 0, 47, tzinfo=ZoneInfo('UTC')).timestamp()]
        closed = cfg.model_copy(deep=True)
        closed.engine.platforms['boss'].rate = {'allowed_hours': ['09:00', '21:00'], 'timezone': 'UTC'}
        reloads = iter([closed, cfg])
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        daily_schedule.wait_until_active(self.cfg, clock=lambda: clock[0], sleep=sleep,
                                        reload=lambda: next(reloads))
        self.assertEqual(sleeps, [13])

    def test_cli_normal_entrypoint_uses_scheduled_boundary(self):
        from job_agent.cli import main
        self.cfg.daily.enabled = False
        with patch.object(daily, 'load_config', return_value=self.cfg), patch.object(daily, '_daily_once') as work:
            self.assertEqual(main(['daily', '--once', '--scheduled']), 1)
        work.assert_not_called()
        self.cfg.daily.enabled = True
        with patch.object(daily, 'load_config', return_value=self.cfg), \
             patch.object(daily_schedule, 'active', return_value=True), \
             patch.object(daily, 'active', return_value=True), patch('builtins.print'):
            self.assertEqual(main(['daily', '--once', '--scheduled']), 0)
        self.assertEqual(read_run('daily', self.home)['status'], 'completed')
