"""Public onboarding diagnostics use fake browser/session and isolated data only."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.ego import EgoBrowser, EgoStartupError
from job_agent.browser.base import FakeBrowser
from job_agent.platforms.session import check_session, SessionResult
from job_agent.service import read_tools, monitor
from job_agent.store import Store


class DiagnosticTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=self.temp.name)
        env.start(); self.addCleanup(env.stop)
        (self.home/'config.yaml').write_text('collect: {platforms: {maimai: {enabled: true}}}\n')
        with Store():
            pass

    def checks(self):
        with patch('job_agent.browser.ego.EgoBrowser') as browser, \
             patch('job_agent.platforms.session.check_session', return_value=SessionResult('maimai', False, 'login_required')) as session, \
             patch('job_agent.service.scoring.setup_checks', return_value={'resume': {'ok': True}}):
            browser.return_value.executable = '/bin/sh'
            result = read_tools.setup_checks()
        return result, session

    def test_anonymous_collection_does_not_require_maimai_app_login(self):
        result, session = self.checks()
        session.assert_not_called()
        self.assertFalse(result['platform_sessions']['required'])
        self.assertEqual(result['platform_sessions']['platforms']['maimai']['status'], 'not_applicable')
        self.assertFalse(result['ego_spaces']['required'])
        self.assertFalse(result['ego_spaces']['verified'])

    def test_monitor_maimai_still_requires_login(self):
        (self.home/'config.yaml').write_text('collect: {platforms: {maimai: {enabled: true}}}\nengine: {monitor: {platforms: [maimai]}}\n')
        result, session = self.checks()
        session.assert_called_once()
        self.assertTrue(result['platform_sessions']['required'])
        self.assertFalse(result['platform_sessions']['ok'])

    def test_delivery_maimai_still_requires_login(self):
        (self.home/'config.yaml').write_text('engine: {platforms: {maimai: {enabled: true, greeting_max_length: 100}}}\n')
        result, session = self.checks()
        session.assert_called_once()
        self.assertTrue(result['platform_sessions']['required'])
        self.assertFalse(result['platform_sessions']['ok'])

    def test_missing_cli_leaves_selected_platform_login_unchecked(self):
        (self.home/'config.yaml').write_text('collect: {platforms: {boss: {enabled: true}}}\n')
        with patch('job_agent.browser.ego.EgoBrowser') as browser, \
             patch('shutil.which', return_value=None), \
             patch('job_agent.platforms.session.check_session') as session, \
             patch('job_agent.service.scoring.setup_checks', return_value={}):
            browser.return_value.executable = '/missing/ego'
            result = read_tools.setup_checks()
        session.assert_not_called()
        self.assertFalse(result['ego']['ok'])
        self.assertTrue(result['platform_sessions']['required'])
        self.assertFalse(result['platform_sessions']['verified'])
        self.assertEqual(result['platform_sessions']['platforms']['boss']['reason'], 'ego_cli_unavailable')
        self.assertEqual(result['platform_sessions']['status'], 'not_checked')

    async def test_optional_and_unchecked_checks_do_not_make_ready_setup_fail(self):
        import job_agent.server as server
        with patch('job_agent.service.read_tools.setup_checks', return_value={
            'database': {'ok': True}, 'ego_spaces': {'ok': False, 'verified': False, 'required': False}}), \
             patch('job_agent.user_data.experience_list', return_value=[]):
            result = (await server.mcp.call_tool('setup_check', {}))[1]
        self.assertTrue(result['ok'])
        self.assertEqual(result['missing'], [])
        self.assertFalse(result['checks']['experience']['required'])
        self.assertEqual(result['checks']['ego_spaces']['status'], 'not_checked')
        with patch('job_agent.service.read_tools.setup_checks', return_value={'database': {'ok': False}}):
            failed = (await server.mcp.call_tool('setup_check', {}))[1]
        self.assertFalse(failed['ok'])
        self.assertEqual(failed['missing'], ['database'])
        self.assertEqual(failed['checks']['database']['status'], 'failed')

    def test_session_preserves_browser_startup_failure_reason(self):
        browser = FakeBrowser()
        with patch.object(browser, 'space', side_effect=EgoStartupError('failed')):
            self.assertEqual(check_session(browser, 'boss').reason, 'ego_startup_failed')

    def test_cli_alert_does_not_instruct_account_login_or_risk_resume(self):
        from job_agent.config import Settings
        from job_agent.service.safety import telegram_alert
        config = Settings.model_validate({'notify': {'enabled': True}})
        with patch('job_agent.observability.notify_once') as send:
            telegram_alert(config, 'boss', 'ego_cli_unavailable')
        text = send.call_args.args[3]
        self.assertIn('可执行路径', text)
        self.assertNotIn('登录', text)
        self.assertNotIn('解除风控', text)

    def test_unchecked_history_is_not_reported_as_passed(self):
        result, _ = self.checks()
        self.assertEqual(result['daily_last_run']['status'], 'not_checked')
        self.assertEqual(result['monitor_diagnostics']['status'], 'not_checked')
        self.assertFalse(result['daily_last_run']['ok'])
        self.assertFalse(result['monitor_diagnostics']['ok'])

    def test_path_cli_is_used_by_execution_and_explicit_path_is_preserved(self):
        with patch('shutil.which', return_value='/custom/bin/ego-browser'):
            browser = EgoBrowser(keepalive_seconds=0)
            self.assertEqual(browser.executable, '/custom/bin/ego-browser')
            self.assertEqual(EgoBrowser('/explicit/ego').executable, '/explicit/ego')
            with patch('job_agent.browser.ego.subprocess.run', side_effect=OSError) as run, \
                 patch.object(browser, '_recover_connection') as recover:
                with self.assertRaises(Exception) as error:
                    browser.space('test')
                self.assertEqual(error.exception.code, 'ego_cli_unavailable')
                self.assertEqual(run.call_args.args[0][0], browser.executable)
                recover.assert_not_called()
        with patch('shutil.which', return_value=None):
            self.assertEqual(EgoBrowser().executable, str(Path('~/.local/bin/ego-browser').expanduser()))

    def test_monitor_keeps_recorded_runtime_identity_separate_from_current_target(self):
        background = {'commit': 'old', 'runtime': '/runtime/old', 'executing_commit': 'old', 'schema_version': 7}
        current = {'commit': 'new', 'runtime': '/runtime/new', 'executing_commit': None, 'schema_version': 8}
        with patch.object(monitor, 'read_run', return_value={'deployment': background}), \
             patch.object(monitor, 'installed', return_value=False), \
             patch('job_agent.service.deployment.status', return_value=current):
            result = monitor.status()
        self.assertEqual(result['deployment'], background)
        self.assertEqual(result['installation_deployment']['commit'], 'new')
        self.assertIsNone(result['client_deployment']['executing_commit'])

    def test_unobserved_monitor_does_not_claim_current_installation_as_running(self):
        with patch.object(monitor, 'read_run', return_value={}), \
             patch.object(monitor, 'installed', return_value=False):
            result = monitor.status()
        self.assertIsNone(result['deployment']['commit'])
        self.assertFalse(result['deployment']['verified'])

    def test_project_reference_caps_are_not_claimed_as_official_platform_limits(self):
        (self.home/'config.yaml').write_text('engine: {platforms: {boss: {daily_limit: 999}}}\n')
        result, _ = self.checks()
        self.assertIn('非平台官方额度', result['platform_limits']['warnings'][0])

    def test_browser_failure_survives_delivery_queue_and_report_without_attempt(self):
        import json
        from job_agent.browser.base import BrowserError, PageTimeout
        from job_agent.browser.ego import EgoCLIUnavailable, EgoConnectionError
        from job_agent.config import Settings
        from job_agent.engine.models import Status
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.service.deliver import preview, confirm
        from job_agent.service.delivery_report import reason_label
        from job_agent.store import SQLiteDeliveryStore
        config = Settings(engine={'dry_run': False, 'live_send_enabled': True, 'platforms': {
            'boss': {'enabled': True, 'greeting': 'hi', 'greeting_max_length': 500}}})
        for error_type in (EgoCLIUnavailable, EgoConnectionError, EgoStartupError, BrowserError, PageTimeout):
            code = error_type.code
            with self.subTest(code=code), SQLiteDeliveryStore(self.home/(code+'.sqlite3'), dry_run=False) as store:
                ident = store.upsert_job(platform='boss', platform_job_id=code, url='https://example.invalid/'+code)
                token = json.loads(preview(store, config, job_ids=[ident]))['token']
                browser = FakeBrowser()
                with patch('job_agent.service.runtime.EgoBrowser', return_value=browser), \
                     patch.object(browser, 'space', side_effect=error_type('failure')) as space, \
                     patch.object(DeliveryEngine, '_deliver') as deliver:
                    text = confirm(store, config, token)
                record = store.records()[0]
                self.assertEqual(record.status, Status.PENDING)
                self.assertEqual(record.reason.value, code)
                self.assertIsNone(record.attempted_at)
                self.assertIn(reason_label(code), text)
                self.assertNotIn('登录状态未知', text)
                deliver.assert_not_called()
                space.assert_called_once()
