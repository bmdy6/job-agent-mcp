import tempfile
import unittest
from pathlib import Path
from job_agent.store import Store
from job_agent.browser.base import FakeBrowser
from job_agent.collect.runner import Collector
from job_agent.config.collect import CollectSettings
from job_agent.store.collection import CollectionRepository


class PauseReportingTests(unittest.TestCase):
    def test_stored_reason_is_reported_without_resuming_or_accessing_site(self):
        class Source:
            platform = 'zhilian'
            def search(self, *args):
                raise AssertionError('paused platform accessed site')
        for reason, expected in [('risk_control', 'risk_control_paused'),
                                 ('unexpected_redirect', 'risk_control_paused'),
                                 ('ops_deep_suspended', 'ops_deep_suspended'),
                                 ('unknown_future_pause', 'platform_paused')]:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                with Store(Path(tmp) / 'jobs.sqlite3') as store:
                    store.pause_platform('zhilian', reason)
                    result = Collector(FakeBrowser(), [Source()], CollectionRepository(store),
                        CollectSettings(platforms={'zhilian': {'enabled': True}}), sleep=lambda _: None).run()
                    self.assertEqual(result['platforms']['zhilian']['error'], expected)
                    self.assertEqual(store.paused_platforms()['zhilian'], reason)

    def test_deep_pause_label_does_not_claim_original_site_risk(self):
        from job_agent.service.delivery_report import reason_label
        self.assertEqual(reason_label('ops_deep_suspended'), '运维深度处理暂停，待复核恢复')

    def test_daily_preserves_durable_pause_without_creating_retry_failure(self):
        import os
        from unittest.mock import patch
        from job_agent.config import Settings
        from job_agent.service.daily import daily_once
        for reason, expected, collection_error in [
                ('risk_control', 'risk_control_paused', 'risk_control_paused'),
                ('ops_deep_suspended', 'ops_deep_suspended', 'risk_control_paused'),
                ('unknown_future_pause', 'platform_paused', 'risk_control_paused'),
                ('ops_deep_suspended', 'ops_deep_suspended', 'ops_deep_suspended'),
                ('unknown_future_pause', 'platform_paused', 'platform_paused')]:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp):
                with Store() as store:
                    store.pause_platform('zhilian', reason)
                cfg = Settings(daily={'enabled': True, 'deliver_enabled': True},
                               engine={'dry_run': False, 'live_send_enabled': True},
                               followup={'enabled': False}, notify={'enabled': False})
                with patch('job_agent.service.daily.send', return_value=[]):
                    result = daily_once(config=cfg, collect_fn=lambda: {
                        'platforms': {'zhilian': {'error': collection_error}}, 'failed': 1})
                self.assertEqual(result['delivery']['zhilian']['stop_reason'], expected)
                self.assertEqual(result['status'], 'completed')
                with Store() as store:
                    self.assertEqual(store.paused_platforms()['zhilian'], reason)

    def test_historical_reason_forms_keep_existing_pause_meaning(self):
        from job_agent.platforms.pause import pause_status
        for raw in ('risk_control', 'risk_control_paused', 'unexpected_redirect'):
            self.assertEqual(pause_status(raw), 'risk_control_paused')
        for raw in ('login_required', 'login_paused'):
            self.assertEqual(pause_status(raw), 'login_paused')
