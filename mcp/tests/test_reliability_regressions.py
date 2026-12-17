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
        for count, failures, expected, degraded, aborted in [
            (5, {'1'}, 5, False, False),
            (5, {'1', '2', '3'}, 3, True, True),
            (5, {'1', '2', '4', '5'}, 5, False, False),
            (5, {'2', '3', '4'}, 4, True, True),
            (2, {'1', '2'}, 2, True, False),
        ]:
            source = Source()
            source.search = lambda space, query: [
                JobListing('boss', str(i), f'https://example.test/{i}', '公司', 'AI工程师')
                for i in range(1, count + 1)] if query.page == 1 else []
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
            self.assertEqual(repo.ingest.call_count, count)
            self.assertEqual(stats.get('detail_degraded', False), degraded)
            self.assertEqual(stats.get('detail_abort_reason'), 'consecutive_detail_errors' if aborted else None)

    def test_refresh_backlog_prioritizes_untried_eligible_under_detail_cap(self):
        self.repo.clock = lambda: self.clock[0]
        for key, filtered, retried in (
            ('eligible-retry-old', False, True), ('eligible-retry-new', False, True),
            ('eligible-fresh-old', False, False), ('eligible-fresh-new', False, False),
            ('filtered-fresh', True, False), ('filtered-retry', True, True),
            ('filtered-poison-1', True, False), ('filtered-poison-2', True, False),
        ):
            listing = JobListing('boss', key, '', 'Example', '工程师')
            self.repo.ingest(listing, ['title_excluded'] if filtered else [])
            if retried:
                self.repo.defer_detail(listing, 'page_timeout')
            self.clock[0] += 1
        eligible = ['eligible-fresh-new', 'eligible-fresh-old', 'eligible-retry-old', 'eligible-retry-new']
        self.assertEqual([j.platform_job_id for j in self.repo.pending_details('boss')], eligible)
        self.assertEqual([j.platform_job_id for j in self.repo.pending_details('boss', include_filtered=True)],
                         eligible + ['filtered-poison-2', 'filtered-poison-1', 'filtered-fresh', 'filtered-retry'])
        source = Source()
        source.search = lambda *args: []
        self.settings.refresh_daily = True
        self.settings.platforms['boss'].daily_page_limit = 1
        self.settings.details_per_page = 2
        stats = self.run_collect([source])['platforms']['boss']
        self.assertEqual(source.details, eligible[:2])
        self.assertEqual(stats['details'], 2)

    def test_51job_timeouts_do_not_trip_the_breaker_again_on_every_refresh(self):
        self.settings.refresh_daily = True
        self.settings.platforms['51job'] = self.settings.platforms['boss'].model_copy(deep=True)
        source = Source('51job')
        source.search = lambda *args: []
        for key in ('1', '2', '3', '4', '5'):
            self.repo.ingest(JobListing('51job', key, '', 'Example', '工程师'),
                             ['title_excluded'] if key in {'1', '2'} else [])

        def detail(space, listing):
            source.details.append(listing.platform_job_id)
            if listing.platform_job_id in {'3', '4', '5'}:
                raise PageTimeout('slow')
            return 'JD'
        source.detail = detail
        first = self.run_collect([source])['platforms']['51job']
        self.assertEqual(first['details_selected'], 5)
        self.assertEqual(first['detail_abort_reason'], 'consecutive_detail_errors')
        self.assertEqual(source.details, ['5', '4', '3'])
        second = self.run_collect([source])['platforms']['51job']
        self.assertEqual(second['details'], 2)
        self.assertEqual(source.details[3:], ['2', '1'])
        self.assertEqual(self.store.get_job(3)['jd'], '')
        self.clock[0] += 86400
        self.assertEqual({j.platform_job_id for j in self.repo.pending_details('51job')}, {'3', '4', '5'})

    def test_page_errors_rotate_backlog_and_preserve_jobs(self):
        from job_agent.browser.base import BrowserError
        for i in range(1, 6):
            self.repo.ingest(JobListing('boss', str(i), f'https://example.test/{i}', '公司', 'AI工程师'), [])
        before = self.store.get_job(5)
        source = Source()
        source.search = lambda *a: []
        calls = []
        def detail(space, listing):
            calls.append(listing.platform_job_id)
            if listing.platform_job_id in {'5', '4', '3'}:
                raise BrowserError('aborted')
            return 'JD'
        source.detail = detail
        result = self.run_collect([source])
        self.assertEqual(calls, ['5', '4', '3'])
        self.assertEqual(result['platforms']['boss']['detail_errors'], 3)
        self.assertEqual(result['failed'], 0)
        self.assertEqual(self.store.get_job(5), before)
        self.assertEqual([j.platform_job_id for j in self.repo.pending_details('boss')][:2], ['2', '1'])
        calls.clear()
        self.run_collect([source])
        self.assertEqual(calls[:2], ['2', '1'])
        self.assertEqual(self.store.get_job(1)['jd'], 'JD')

    def test_mixed_page_errors_share_counter_and_success_resets(self):
        from job_agent.browser.base import BrowserError
        for i in range(7, 0, -1):
            self.repo.ingest(JobListing('boss', str(i), '', '公司', 'AI工程师'), [])
        source = Source()
        source.search = lambda *a: []
        calls = []
        def detail(space, listing):
            ident = listing.platform_job_id
            calls.append(ident)
            if ident in {'1', '4', '6'}:
                raise PageTimeout('slow')
            if ident in {'2', '5'}:
                raise BrowserError('aborted')
            return 'JD'
        source.detail = detail
        result = self.run_collect([source])['platforms']['boss']
        self.assertEqual(calls, ['1', '2', '3', '4', '5', '6'])
        self.assertEqual(result['detail_timeouts'], 3)
        self.assertEqual(result['detail_errors'], 5)
        self.assertEqual(result['details'], 1)

    def test_platform_errors_are_never_isolated_or_rotated(self):
        from job_agent.browser.base import BrowserError, SpaceUnavailable
        from job_agent.collect.deadline import CollectionTimeout
        from job_agent.platforms.boss.pages import CollectionError as BossError
        from job_agent.platforms.liepin.pages import CollectionError as LiepinError
        from job_agent.platforms.job51.pages import CollectionError as Job51Error
        from job_agent.platforms.zhilian.pages import CollectionError as ZhilianError
        codes = {'risk_control', 'unexpected_redirect', 'login_required', 'login_expired',
                 'auth_required', 'space_unavailable', 'task_space', 'ego_cli_unavailable',
                 'ego_connection_error', 'ego_startup_failed'}
        errors = [cls('fatal') for cls in (SpaceUnavailable, CollectionTimeout, BossError,
                                          LiepinError, Job51Error, ZhilianError)]
        for code in codes:
            error = BrowserError(code)
            error.code = code
            errors.append(error)
        for error in errors:
            with self.subTest(error=type(error).__name__, code=error.code):
                repo = Mock()
                repo.next_page.return_value = None
                repo.pending_details.return_value = [JobListing('boss', '1', '', '公司', 'AI工程师')]
                source = Source()
                source.detail = Mock(side_effect=error)
                stats = dict(pages=0, jobs=0, details=0, timeout_seconds=100)
                with self.assertRaises(type(error)):
                    list(Collector(self.browser, [source], repo, self.settings)._platform_pages(source, None, stats))
                repo.defer_detail.assert_not_called()
                self.assertNotIn('detail_errors', stats)

    def test_zhilian_poison_does_not_abort_192_healthy_details(self):
        from job_agent.browser.base import BrowserError
        from job_agent.store.collection import CollectionRepository
        for i in range(193):
            self.repo.ingest(JobListing('zhilian', str(i), f'https://example.test/{i}', '公司', 'AI工程师'), [])
        source = Source('zhilian')
        source.search = lambda *a: []
        calls = []
        def detail(space, listing):
            calls.append(listing.platform_job_id)
            if listing.platform_job_id == '192':
                raise BrowserError('aborted detail navigation')
            return 'JD'
        source.detail = detail
        settings = self.settings.model_copy(deep=True)
        settings.platforms['zhilian'] = settings.platforms['boss'].model_copy(deep=True)
        settings.details_per_page = 10
        result = self.run_collect([source], settings)
        self.assertEqual(len(calls), 193)
        self.assertEqual(result['platforms']['zhilian']['details'], 192)
        self.assertEqual(result['platforms']['zhilian']['detail_errors'], 1)
        self.assertEqual(result['failed'], 0)
        # Marker survives reopening and a list refresh, with no schema upgrade.
        from job_agent.store import Store
        schema = self.store.connection.execute('PRAGMA user_version').fetchone()[0]
        reopened = Store(self.path)
        self.addCleanup(reopened.close)
        repo = CollectionRepository(reopened)
        repo.ingest(JobListing('zhilian', '192', '', '公司', 'AI工程师'), [])
        repo.ingest(JobListing('zhilian', 'new', '', '公司', 'AI工程师'), [])
        self.assertEqual([j.platform_job_id for j in repo.pending_details('zhilian', limit=1)], ['new'])
        self.assertEqual(reopened.connection.execute('PRAGMA user_version').fetchone()[0], schema)
