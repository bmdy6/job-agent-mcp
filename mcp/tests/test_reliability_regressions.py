import unittest
from unittest.mock import Mock
from tests.test_pause_auto_resume import PauseAutoResumeTest, pause, controller
from job_agent.config import Settings
from job_agent.service.followup import notify_report
from job_agent.platforms.session import SessionResult


class Reports(unittest.TestCase):
    def test_missing_preview_key(self):
        for report in ({}, {'mode': 'paused'}, {'mode': 'preview', 'items': [{}]},
                       {'mode': 'preview', 'preview_key': 'x', 'items': []}):
            self.assertEqual(notify_report(Mock(), Settings(), report), [])


class LoginRecovery(PauseAutoResumeTest):
    def test_login_backoff(self):
        _, _, repo = self.env
        pause(repo)
        ctl, check = controller(self.env, False)
        check.return_value = SessionResult('boss', False, 'login_required')
        now = 1800007200
        for _ in range(5):
            self.assertEqual(ctl.try_auto_resume('boss', now_ts=now)['next_probe_at'], now + 1800)
            now += 1800
        check.return_value = SessionResult('boss', True, '')
        self.assertTrue(ctl.try_auto_resume('boss', now_ts=now)['resumed'])

from tests.test_collect import CollectTest, Source
from job_agent.browser.base import PageTimeout
from job_agent.collect.runner import Collector
from job_agent.platforms.base import JobListing


class DetailRecovery(CollectTest):
    def test_timeout_sequences(self):
        for failures, expected in [({'1'}, 5), ({'1', '2', '3'}, 3), ({'1', '2', '4', '5'}, 5)]:
            source = Source()
            source.search = lambda space, query: [
                JobListing('boss', str(i), f'https://example.test/{i}', '公司', 'AI工程师')
                for i in range(1, 6)] if query.page == 1 else []
            calls = []
            def detail(space, listing):
                calls.append(listing.platform_job_id)
                if listing.platform_job_id in failures:
                    raise PageTimeout('stale')
                return 'JD'
            source.detail = detail
            settings = self.settings.model_copy(deep=True)
            settings.details_per_page = 5
            # Use a repository mock to keep each sequence independent.
            repo = Mock()
            repo.next_page.side_effect = [1, 2]
            repo.reserve_page.return_value = True
            repo.contains.return_value = False
            repo.ingest.return_value = {'jd': '', 'hr_name': ''}
            repo.pending_details.return_value = []
            stats = dict(pages=0, jobs=0, new=0, refreshed=0, filtered=0, details=0, timeout_seconds=100)
            list(Collector(self.browser, [source], repo, settings)._platform_pages(source, None, stats))
            self.assertEqual(len(calls), expected)
            self.assertEqual(stats['detail_timeouts'], len(failures))
            self.assertEqual(repo.ingest.call_count, 5)
