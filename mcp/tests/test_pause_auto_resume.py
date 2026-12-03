"""Half-open recovery never uses a real browser or user database."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.platforms.session import SessionResult
from job_agent.service import safety
from job_agent.store import Store
from job_agent.store.automation import AutomationRepository


def pause(repo, platform='boss', reason='risk_control', at=1800000000):
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat()
    repo.db.execute('INSERT OR REPLACE INTO platform_pauses VALUES(?,?,?)',
                    (platform, reason, stamp))
    return stamp


def controller(env, ok):
    store, config, repo = env
    check = Mock(return_value=SessionResult('boss', ok, '' if ok else 'risk_control'))
    return safety.PlatformSafety(None, store, config, check=check, alert=lambda *a: None), check


class PauseAutoResumeTest(unittest.TestCase):
    if not hasattr(unittest.TestCase, 'enterContext'):
        def enterContext(self, cm):
            result = cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
            return result

    def setUp(self):
        temporary_home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            'JOB_AGENT_HOME': temporary_home,
            'JOB_AGENT_TESTING': '1',
        }))
        config = Settings(notify={'enabled': False}, engine={'dry_run': False},
                          daily={'enabled': True, 'deliver_enabled': False},
                          followup={'enabled': False})
        config.collect.platforms['boss'].enabled = True
        store = self.enterContext(Store())
        self.env = store, config, AutomationRepository(store)

    def test_cooldown_has_zero_probe_or_lock_calls(self):
        store, config, repo = self.env
        pause(repo)
        probe = Mock()
        lock = Mock(side_effect=AssertionError('cooldown must not acquire lock'))
        self.enterContext(patch('job_agent.browser.platform_lock.platform_lock', lock))
        self.assertTrue(safety.try_auto_resume_paused_platforms(store, config, now_ts=1800007199, prober=probe) == {})
        probe.assert_not_called()
        lock.assert_not_called()

    def test_healthy_clears_pause_and_probe_state(self):
        _, _, repo = self.env
        stamp = pause(repo)
        repo.set_state('boss', 'pause_probe', dict(paused_at=stamp, attempts=2, next_probe_at=1800007200))
        ctl, check = controller(self.env, True)
        res = ctl.try_auto_resume('boss', now_ts=1800007200)
        self.assertTrue(res['resumed'] and res['probed'] and res['auto'])
        self.assertTrue(repo.pause_token('boss') is None)
        self.assertTrue(repo.state('boss', 'pause_probe') == {})
        check.assert_called_once()

    def test_failed_probes_backoff_and_cap(self):
        _, _, repo = self.env
        pause(repo)
        ctl, check = controller(self.env, False)
        now = 1800007200
        for attempts, delay in enumerate([14400, 28800, 86400, 86400, 86400], 1):
            res = ctl.try_auto_resume('boss', now_ts=now)
            self.assertTrue(not res['resumed'] and res['probed'])
            state = repo.state('boss', 'pause_probe')
            self.assertTrue(state == dict(paused_at=repo.pause_token('boss')[1], attempts=attempts, last_probe_at=now, next_probe_at=now + delay))
            self.assertTrue(not ctl.try_auto_resume('boss', now_ts=now + delay - 1)['probed'])
            self.assertTrue(check.call_count == attempts)
            now += delay

    def test_fresh_pause_resets_backoff(self):
        _, _, repo = self.env
        pause(repo)
        ctl, _ = controller(self.env, False)
        ctl.try_auto_resume('boss', now_ts=1800007200)
        ctl.pause('boss')
        self.assertTrue(repo.state('boss', 'pause_probe') == {})
        pause(repo, at=1800100000)
        repo.set_state('boss', 'pause_probe', dict(paused_at='old', attempts=8, next_probe_at=9999999999))
        self.assertTrue(not ctl.try_auto_resume('boss', now_ts=1800107199)['probed'])
        self.assertTrue(ctl.try_auto_resume('boss', now_ts=1800107200)['probed'])
        self.assertTrue(repo.state('boss', 'pause_probe')['attempts'] == 1)

    def test_disabled_and_manual_reasons_skipped(self):
        store, config, repo = self.env
        for settings in (config.collect.platforms, config.engine.platforms):
            settings['boss'].enabled = False
        pause(repo)
        pause(repo, 'zhilian', 'login_required')
        probe = Mock()
        self.assertTrue(safety.try_auto_resume_paused_platforms(store, config, now_ts=1800010000, prober=probe) == {})
        probe.assert_not_called()

    def test_platform_errors_are_isolated(self):
        store, config, repo = self.env
        config.collect.platforms['zhilian'].enabled = True
        pause(repo)
        pause(repo, 'zhilian')

        def probe(platform, now_ts):
            if platform == 'boss':
                raise RuntimeError('test failure')
            return {'probed': True, 'resumed': True}
        self.assertTrue(safety.try_auto_resume_paused_platforms(store, config, now_ts=1800010000, prober=probe) == {'zhilian': {'probed': True, 'resumed': True}})

    def test_invalid_timestamp_is_not_due_1(self):
        stamp = ''
        self.assertTrue(safety.pause_probe_due(('risk_control', stamp), {}, 1800010000) is False)

    def test_invalid_timestamp_is_not_due_2(self):
        stamp = 'garbage'
        self.assertTrue(safety.pause_probe_due(('risk_control', stamp), {}, 1800010000) is False)

    def test_invalid_timestamp_is_not_due_3(self):
        stamp = None
        self.assertTrue(safety.pause_probe_due(('risk_control', stamp), {}, 1800010000) is False)

    def test_invalid_timestamp_is_not_due_4(self):
        stamp = '999999999999'
        self.assertTrue(safety.pause_probe_due(('risk_control', stamp), {}, 1800010000) is False)

    def test_daily_probes_before_collection(self):
        from job_agent.service import daily
        store, config, repo = self.env
        pause(repo)
        events = []

        def probe(platform, now_ts):
            events.append('probe')
            return {'probed': True, 'resumed': False}
        real = safety.try_auto_resume_paused_platforms
        self.enterContext(patch.object(safety, 'try_auto_resume_paused_platforms', lambda s, c: real(s, c, now_ts=1800007200, prober=probe)))
        self.enterContext(patch.object(daily, 'send', lambda *a, **kw: []))

        def collect():
            events.append('collect')
            return {'platforms': {}}
        result = daily.daily_once(config=config, collect_fn=collect)
        self.assertTrue(events == ['probe', 'collect'])
        self.assertTrue(result['auto_resume']['boss']['probed'])

    def test_transient_read_only_probe_and_cleanup(self):
        store, config, repo = self.env
        pause(repo)
        browser = Mock()
        factory = Mock(return_value=browser)
        check = Mock(return_value=SessionResult('boss', True, '', True))
        self.enterContext(patch('job_agent.browser.ego.EgoBrowser', factory))
        self.enterContext(patch.object(safety, 'check_session', check))
        results = safety.try_auto_resume_paused_platforms(store, config, now_ts=1800007200)
        self.assertTrue(results['boss']['resumed'])
        check.assert_called_once()
        space = check.call_args.args[2]
        self.assertTrue(space.startswith('job-agent recovery boss '))
        self.assertTrue(space != config.collect.task_space_name)
        browser.shutdown.assert_called_once_with(space, finish=True)
        factory.assert_called_once_with(keepalive_seconds=0, human_input=config.browser.human_input)

    def test_busy_platform_does_not_prevent_next_probe(self):
        from contextlib import contextmanager
        from job_agent.browser.platform_lock import PlatformBusy
        store, config, repo = self.env
        config.collect.platforms['zhilian'].enabled = True
        pause(repo)
        pause(repo, 'zhilian')

        @contextmanager
        def lock(platform):
            if platform == 'boss':
                raise PlatformBusy('busy')
            yield
        self.enterContext(patch('job_agent.browser.platform_lock.platform_lock', lock))
        probe = Mock(return_value={'probed': True})
        self.assertTrue(list(safety.try_auto_resume_paused_platforms(store, config, now_ts=1800007200, prober=probe)) == ['zhilian'])
        probe.assert_called_once_with('zhilian', 1800007200)

    def test_daily_recovery_errors_and_dry_run_1(self):
        dry_run = True
        from job_agent.service import daily
        _, config, _ = self.env
        config.engine.dry_run = dry_run
        probe = Mock(side_effect=RuntimeError('recovery unavailable'))
        collect = Mock(return_value={'platforms': {}})
        self.enterContext(patch.object(safety, 'try_auto_resume_paused_platforms', probe))
        self.enterContext(patch.object(daily, 'send', lambda *a, **kw: []))
        result = daily.daily_once(config=config, collect_fn=collect)
        collect.assert_called_once()
        self.assertTrue('auto_resume' not in result)
        self.assertTrue(probe.call_count == (0 if dry_run else 1))

    def test_daily_recovery_errors_and_dry_run_2(self):
        dry_run = False
        from job_agent.service import daily
        _, config, _ = self.env
        config.engine.dry_run = dry_run
        probe = Mock(side_effect=RuntimeError('recovery unavailable'))
        collect = Mock(return_value={'platforms': {}})
        self.enterContext(patch.object(safety, 'try_auto_resume_paused_platforms', probe))
        self.enterContext(patch.object(daily, 'send', lambda *a, **kw: []))
        result = daily.daily_once(config=config, collect_fn=collect)
        collect.assert_called_once()
        self.assertTrue('auto_resume' not in result)
        self.assertTrue(probe.call_count == (0 if dry_run else 1))

    def test_missing_pause_and_changed_pause_are_not_cleared(self):
        _, _, repo = self.env
        ctl, check = controller(self.env, True)
        self.assertTrue(not ctl.try_auto_resume('boss', now_ts=1800007200)['probed'])
        check.assert_not_called()
        pause(repo)

        def changed(*args, **kwargs):
            pause(repo, at=1800007201)
            return SessionResult('boss', True, '', True)
        ctl.check = changed
        res = ctl.try_auto_resume('boss', now_ts=1800007200)
        self.assertTrue(not res['resumed'] and res['reason'] == 'pause_changed')
        self.assertTrue(repo.pause_token('boss') is not None)
        self.assertTrue(repo.state('boss', 'pause_probe') == {})

    def test_probe_exception_still_closes_transient_space(self):
        store, config, repo = self.env
        pause(repo)
        browser = Mock()
        self.enterContext(patch('job_agent.browser.ego.EgoBrowser', Mock(return_value=browser)))
        self.enterContext(patch.object(safety, 'check_session', Mock(side_effect=RuntimeError('test failure'))))
        self.assertTrue(safety.try_auto_resume_paused_platforms(store, config, now_ts=1800007200) == {})
        browser.shutdown.assert_called_once()
        self.assertTrue(browser.shutdown.call_args.kwargs == {'finish': True})
        self.assertTrue(repo.pause_token('boss') is not None)

    def test_engine_only_enabled_redirect_can_recover(self):
        store, config, repo = self.env
        config.collect.platforms['boss'].enabled = False
        from job_agent.config.engine import PlatformSettings
        config.engine.platforms['boss'] = PlatformSettings(enabled=True, greeting='您好', greeting_max_length=10)
        pause(repo, reason='unexpected_redirect')
        ctl, check = controller(self.env, True)
        result = safety.try_auto_resume_paused_platforms(store, config, now_ts=1800007200, prober=lambda platform, now_ts: ctl.try_auto_resume(platform, now_ts=now_ts))
        self.assertTrue(result['boss']['resumed'])
        check.assert_called_once()


if __name__ == '__main__':
    unittest.main()
