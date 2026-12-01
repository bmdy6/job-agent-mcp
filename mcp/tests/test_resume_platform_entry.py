import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.platforms.session import SessionResult
from job_agent.service.safety import resume_platform
from job_agent.store import Store
from job_agent.store.automation import AutomationRepository
from job_agent.user_action import _space_id, account_action


class ResumeEntryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, JOB_AGENT_HOME=self.tmp.name)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.config = Settings()
        self.browser = Mock()
        for target, value in (
            ('job_agent.config.load_config', self.config),
            ('job_agent.browser.ego.EgoBrowser', self.browser),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with Store() as store:
            repo = AutomationRepository(store)
            repo.pause('51job')
            self.token = repo.pause_token('51job')

    def token_now(self):
        with Store() as store:
            return AutomationRepository(store).pause_token('51job')

    def clear_pause(self):
        with Store() as store:
            AutomationRepository(store).resume('51job', expected=self.token)

    def assert_owned_cleanup(self, probe):
        space = probe.call_args.args[2]
        self.assertNotEqual(space, self.config.collect.task_space_name)
        self.assertIn('51job', space)
        self.browser.shutdown.assert_called_once_with(space, finish=True)

    def test_other_process_busy_never_constructs_browser_or_changes_pause(self):
        code = (
            "from job_agent.browser.platform_lock import platform_lock; import sys\n"
            "with platform_lock('51job'):\n"
            " print('locked', flush=True)\n"
            " sys.stdin.read()\n"
        )
        proc = subprocess.Popen(
            [sys.executable, '-c', code], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual(proc.stdout.readline().strip(), 'locked')
            with patch('job_agent.browser.ego.EgoBrowser') as browser:
                result = resume_platform('51job')
            self.assertEqual(result['reason'], 'platform_busy')
            self.assertFalse(result['resumed'])
            browser.assert_not_called()
            self.assertEqual(self.token_now(), self.token)
        finally:
            proc.communicate('', timeout=5)

    def test_unpaused_resume_still_checks_login_and_risk(self):
        self.clear_pause()
        for reason in ('login_required', 'risk_control'):
            with self.subTest(reason=reason):
                self.browser.reset_mock()
                session = SessionResult('51job', False, reason)
                with patch('job_agent.service.safety.check_session', return_value=session) as probe:
                    result = resume_platform('51job')
                self.assertEqual(result, {'resumed': False, **session.as_dict()})
                self.assert_owned_cleanup(probe)
                if reason == 'risk_control':
                    self.assertIsNotNone(self.token_now())
                else:
                    self.assertIsNone(self.token_now())

    def test_unpaused_success_preserves_session_fields(self):
        self.clear_pause()
        session = SessionResult('51job', True, '', True, 'professional')
        with patch('job_agent.service.safety.check_session', return_value=session) as probe:
            result = resume_platform('51job')
        self.assertEqual(result, {**session.as_dict(), 'resumed': True})
        self.assert_owned_cleanup(probe)

    def test_exception_preserves_pause_and_finishes_only_owned_space(self):
        with patch('job_agent.service.safety.check_session', side_effect=RuntimeError('synthetic')) as probe:
            with self.assertRaises(RuntimeError):
                resume_platform('51job')
        self.assertEqual(self.token_now(), self.token)
        self.assert_owned_cleanup(probe)

    def test_real_resume_retains_newer_pause_and_pause_notification(self):
        def check(browser, platform, space, **kwargs):
            with Store() as store:
                AutomationRepository(store).pause(platform)
            return SessionResult(platform, True, '', True)

        with patch('job_agent.service.safety.check_session', side_effect=check), \
                patch('job_agent.service.safety.rearm_account_actions') as rearm:
            result = resume_platform('51job')
        self.assertEqual(result['reason'], 'pause_changed')
        self.assertIsNotNone(self.token_now())
        self.assertEqual(rearm.call_count, 1)
        self.assertEqual(rearm.call_args.kwargs, {'space': self.config.collect.task_space_name})
        self.assertEqual(rearm.call_args.args[2], ('login_required', 'account_type'))

    def test_failed_check_holds_lock_through_owned_cleanup(self):
        from job_agent.browser.platform_lock import platform_lock, PlatformBusy

        def assert_locked(*args, **kwargs):
            with self.assertRaises(PlatformBusy):
                with platform_lock('51job'):
                    pass

        def check(browser, platform, space, **kwargs):
            assert_locked()
            return SessionResult(platform, False, 'login_required')

        self.browser.shutdown.side_effect = assert_locked
        with patch('job_agent.service.safety.check_session', side_effect=check) as probe, \
                patch('job_agent.service.safety.rearm_account_actions') as rearm:
            result = resume_platform('51job')
        self.assertFalse(result['resumed'])
        self.assertEqual(self.token_now(), self.token)
        rearm.assert_not_called()
        self.assert_owned_cleanup(probe)
        with platform_lock('51job'):
            pass

    def test_success_uses_dedicated_space_and_clears_original_pause(self):
        self.config.engine.platforms['51job'].expected_account_type = 'professional'
        with patch('job_agent.service.safety.check_session', return_value=SessionResult('51job', True, '', True)) as probe, \
                patch('job_agent.service.safety.rearm_account_actions') as rearm:
            result = resume_platform('51job')
        self.assertTrue(result['resumed'])
        self.assertIsNone(self.token_now())
        self.assertEqual(probe.call_args.kwargs, {'expected_account_type': 'professional'})
        self.assertEqual(rearm.call_count, 2)
        self.assertEqual(rearm.call_args_list[0].kwargs, {'space': self.config.collect.task_space_name})
        self.assertEqual(rearm.call_args_list[1].args[2], ('risk_control', 'unexpected_redirect'))
        self.assert_owned_cleanup(probe)

    def test_session_alerts_share_stable_destination_dedup_and_scoped_rearm(self):
        self.config.notify = Settings(notify={'enabled': True, 'channels': {
            'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'},
        }}).notify
        stable = self.config.collect.task_space_name
        other = 'synthetic monitor'
        for reason in ('login_required', 'account_type'):
            with self.subTest(reason=reason):
                with Store() as store:
                    account_action(self.config, store, '51job', reason, impact='synthetic', space=other)
                session = SessionResult('51job', False, reason)
                with patch('job_agent.service.safety.check_session', return_value=session) as probe, \
                        patch('job_agent.notify.send_one', return_value={'success': True}) as send:
                    resume_platform('51job')
                    first_space = probe.call_args.args[2]
                    resume_platform('51job')
                    second_space = probe.call_args.args[2]
                self.assertNotEqual(first_space, second_space)
                self.assertEqual(send.call_count, 1)
                body = send.call_args.args[2]
                self.assertIn(stable, body)
                self.assertNotIn(first_space, body)
                self.assertNotIn(second_space, body)
                self.assertEqual(self.browser.shutdown.call_args_list[-2].args, (first_space,))
                self.assertEqual(self.browser.shutdown.call_args_list[-1].args, (second_space,))
                with patch('job_agent.service.safety.check_session', return_value=SessionResult('51job', True, '', True)):
                    self.assertTrue(resume_platform('51job')['resumed'])
                with Store() as store:
                    scopes = store.latest_run('ops_account_recovery:51job')[reason]
                self.assertEqual(set(scopes), {_space_id(stable), _space_id(other)})
                self.assertFalse(scopes[_space_id(stable)]['active'])
                self.assertTrue(scopes[_space_id(other)]['active'])
                with patch('job_agent.service.safety.check_session', return_value=session), \
                        patch('job_agent.notify.send_one', return_value={'success': True}) as send:
                    resume_platform('51job')
                self.assertEqual(send.call_count, 1)
