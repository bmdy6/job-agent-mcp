import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from job_agent.config import Settings
from job_agent.store import Store
from job_agent.store.automation import AutomationRepository
from job_agent.service.safety import resume_platform, PlatformSafety
from job_agent.platforms.session import SessionResult

class ResumeEntryTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.env=patch.dict(os.environ,JOB_AGENT_HOME=self.tmp.name);self.env.start();self.addCleanup(self.env.stop)
        self.config=Settings()
        with Store() as store:
            repo=AutomationRepository(store);repo.pause('51job');self.token=repo.pause_token('51job')
    def token_now(self):
        with Store() as store:return AutomationRepository(store).pause_token('51job')
    def test_other_process_busy_never_constructs_browser_or_changes_pause(self):
        code="from job_agent.browser.platform_lock import platform_lock; import sys;\nwith platform_lock('51job'):\n print('locked',flush=True);sys.stdin.read()"
        proc=subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(),'locked')
            with patch('job_agent.browser.ego.EgoBrowser') as browser:
                result=resume_platform('51job')
            self.assertEqual(result['reason'],'platform_busy');self.assertFalse(result['resumed']);browser.assert_not_called()
            self.assertEqual(self.token_now(),self.token)
        finally:
            proc.communicate('',timeout=5)
    def test_no_pause_is_no_browser_noop(self):
        with Store() as store:AutomationRepository(store).resume('51job',expected=self.token)
        with patch('job_agent.browser.ego.EgoBrowser') as browser:
            result=resume_platform('51job')
        browser.assert_not_called();self.assertTrue(result['resumed']);self.assertEqual(result['reason'],'not_paused')
    def test_exception_preserves_pause_and_finishes_only_owned_space(self):
        browser=Mock()
        with patch('job_agent.config.load_config',return_value=self.config),patch('job_agent.browser.ego.EgoBrowser',return_value=browser),patch.object(PlatformSafety,'resume',side_effect=RuntimeError('synthetic')):
            with self.assertRaises(RuntimeError):resume_platform('51job')
        self.assertEqual(self.token_now(),self.token)
        name=browser.shutdown.call_args.args[0]
        self.assertNotEqual(name,self.config.collect.task_space_name);self.assertIn('51job',name)
        browser.shutdown.assert_called_once_with(name,finish=True)
    def test_real_resume_retains_newer_pause_and_notification(self):
        browser=Mock();seen=[]
        def inspect(safety,platform):
            seen.append(safety.space_name);safety.repo.pause(platform)
            return SessionResult(platform,True,'',True)
        with patch('job_agent.config.load_config',return_value=self.config),patch('job_agent.browser.ego.EgoBrowser',return_value=browser),patch.object(PlatformSafety,'inspect',inspect),patch('job_agent.service.safety.rearm_account_actions') as rearm:
            result=resume_platform('51job')
        self.assertEqual(result['reason'],'pause_changed');self.assertIsNotNone(self.token_now());rearm.assert_not_called()
        self.assertNotEqual(seen[0],self.config.collect.task_space_name)
    def test_failed_check_preserves_original_pause_and_notification(self):
        from job_agent.browser.platform_lock import platform_lock, PlatformBusy
        browser=Mock()
        def inspect(safety,platform):
            with self.assertRaises(PlatformBusy):
                with platform_lock(platform):pass
            return SessionResult(platform,False,'login_required')
        with patch('job_agent.config.load_config',return_value=self.config),patch('job_agent.browser.ego.EgoBrowser',return_value=browser),patch.object(PlatformSafety,'inspect',inspect),patch('job_agent.service.safety.rearm_account_actions') as rearm:
            result=resume_platform('51job')
        self.assertFalse(result['resumed']);self.assertEqual(self.token_now(),self.token);rearm.assert_not_called()
        with platform_lock('51job'):pass

    def test_success_uses_dedicated_space_and_clears_original_pause(self):
        browser=Mock();seen=[]
        def inspect(safety,platform):
            seen.append(safety.space_name);return SessionResult(platform,True,'',True)
        with patch('job_agent.config.load_config',return_value=self.config),patch('job_agent.browser.ego.EgoBrowser',return_value=browser),patch.object(PlatformSafety,'inspect',inspect),patch('job_agent.service.safety.rearm_account_actions') as rearm:
            result=resume_platform('51job')
        self.assertTrue(result['resumed']);self.assertIsNone(self.token_now());rearm.assert_called_once()
        browser.shutdown.assert_called_once_with(seen[0],finish=True)
