import os
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from job_agent.browser.base import BrowserError, FakeBrowser
from job_agent.config import Settings
from job_agent.config.collect import CollectSettings
from job_agent.collect.runner import Collector
from job_agent.platforms.base import JobListing
from job_agent.store import Store
from job_agent.store.collection import CollectionRepository


class Source:
    def __init__(self, platform='boss', fail=False):
        self.platform, self.fail = platform, fail
        self.calls, self.details = [], []

    def search(self, space, query):
        self.calls.append(query)
        if self.fail:
            raise BrowserError('risk')
        if query.page > 2:
            return []
        return [JobListing(self.platform, '1', 'https://example.test/1', '公司', 'AI工程师', salary='10-20K'),
                JobListing(self.platform, '2', 'https://example.test/2', '外包', '销售', salary='5-7K')]

    def detail(self, space, listing):
        self.details.append(listing.platform_job_id)
        return 'JD正文'


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=self.temp.name)
        env.start(); self.addCleanup(env.stop)
        self.path = Path(self.temp.name)/'jobs.sqlite3'
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.repo = CollectionRepository(self.store)
        self.browser = FakeBrowser()
        self.clock = [1795478400.0]
        self.sleeps = []
        self.settings = CollectSettings(keywords=['AI'], cities=['苏州'], fetch_jd=True,
            platforms={'boss': {'enabled': True, 'daily_page_limit': 20},
                       'liepin': {'enabled': True}},
            filters={'salary_min_k': 8, 'title_exclude': ['销售'], 'blocked_companies': ['外包']})

    def run_collect(self, sources, settings=None):
        def sleep(delay):
            self.sleeps.append(delay)
            self.clock[0] += delay
        return Collector(self.browser, sources, self.repo, settings or self.settings,
                         clock=lambda: self.clock[0], sleep=sleep, alert=lambda *a: None).run()

    def test_fit_blocks_refresh_and_backlog(self):
        from job_agent.domain.fit import FitPolicy
        source = Source()
        self.settings.refresh_daily = True
        self.settings.filters.fit = FitPolicy(excluded_employers=['公司','外包'])
        self.repo.ingest(JobListing('boss', '1', 'https://example.test/1', '公司', 'AI工程师'), [])
        self.run_collect([source])
        self.assertEqual(source.details, [])
        self.assertEqual(len(self.store.list_jobs()), 1)

    def test_dedup_filter_and_details(self):
        source = Source()
        self.run_collect([source])
        self.assertEqual(len(self.store.list_jobs()), 2)
        self.assertEqual(source.details, ['1'])
        self.assertEqual(self.store.get_job(1)['jd'], 'JD正文')
        self.assertEqual(set(self.repo.filters(2)), {'salary_below_min', 'title_excluded', 'company_blocked'})
        self.assertTrue(all(0 < d <= .25 for d in self.sleeps))
        self.assertGreaterEqual(self.clock[0]-1795478400.0,24)
        self.run_collect([source])
        self.assertEqual(len(source.calls), 3)

    def test_budget_resume_next_day(self):
        limited = self.settings.model_copy(deep=True)
        limited.platforms['boss'].daily_page_limit = 1
        source = Source()
        self.run_collect([source], limited)
        self.run_collect([source], limited)
        self.assertEqual([q.page for q in source.calls], [1])
        self.clock[0] += 86400
        self.run_collect([source], limited)
        self.assertEqual([q.page for q in source.calls], [1, 2])

    def test_one_platform_error_does_not_block_other(self):
        bad, good = Source(fail=True), Source('liepin')
        result = self.run_collect([bad, good])
        self.assertEqual(result['platforms']['boss']['error'], 'browser_error')
        self.assertEqual(len(bad.calls), 1)
        self.assertEqual(len(good.calls), 3)
        self.assertEqual(len(self.store.list_jobs(platform='liepin')), 2)

    def test_interrupted_detail_preserves_completed_lists_without_duplicate(self):
        source = Source()
        def interrupt(*a):
            raise KeyboardInterrupt
        source.detail = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_collect([source])
        source = Source()
        self.run_collect([source])
        self.assertEqual(source.calls, [])
        self.assertEqual(len(self.store.list_jobs()), 2)
        self.assertEqual(self.repo.status()['pages_today']['boss'], 3)
        self.assertEqual(source.details, ['1'])
        self.assertEqual(self.store.get_job(1)['jd'], 'JD正文')

    def test_config_validates_interval_and_platform(self):
        with self.assertRaises(ValueError):
            CollectSettings(interval_seconds=[15, 8])
        with self.assertRaises(ValueError):
            CollectSettings(platforms={'unknown': {}})
        self.assertEqual(Settings(collect={}).collect.task_space_name, 'job-agent 采集')

class MoreCollectTest(unittest.TestCase):
    setUp = CollectTest.setUp
    run_collect = CollectTest.run_collect
    def test_restart_uses_persisted_cursor(self):
        limited = self.settings.model_copy(deep=True)
        limited.platforms['boss'].daily_page_limit = 1
        self.run_collect([Source()], limited)
        self.store.close()
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.repo = CollectionRepository(self.store)
        source = Source()
        self.clock[0] += 86400
        self.run_collect([source], limited)
        self.assertEqual(source.calls[0].page, 2)

    def test_failed_request_consumes_quota(self):
        source = Source(fail=True)
        limited = self.settings.model_copy(deep=True)
        limited.platforms['boss'].daily_page_limit = 1
        self.run_collect([source], limited)
        self.run_collect([source], limited)
        self.assertEqual(len(source.calls), 1)
        self.assertEqual(self.repo.status()['pages_today']['boss'], 1)

    def test_lock_prevents_second_worker(self):
        with self.repo.exclusive() as acquired:
            self.assertTrue(acquired)
            result = self.run_collect([Source()])
        self.assertTrue(result['busy'])
        self.assertFalse(self.browser.spaces)

    def test_filter_is_visible_to_existing_tools_and_reversible(self):
        self.run_collect([Source()])
        self.assertEqual(self.store.get_job(2)['legacy_status'], 'filtered')
        listing = JobListing('boss', '2', '', '正常公司', 'AI', salary='10-20K')
        self.repo.ingest(listing, [])
        self.assertIsNone(self.store.get_job(2)['legacy_status'])
        self.assertEqual(self.repo.filters(2), [])

    def test_refresh_preserves_imported_state_unless_hard_filtered(self):
        listing = JobListing('boss', 'old', '', '公司', 'AI', salary='10-20K')
        row_id = self.store.upsert_job(platform='boss', platform_job_id='old',
                                       legacy_status='approved', legacy_score=90, legacy_score_reason='原评分')
        self.repo.ingest(listing, [])
        self.assertEqual(self.store.get_job(row_id)['legacy_status'], 'approved')
        self.assertEqual(self.store.get_job(row_id)['legacy_score_reason'], '原评分')
        self.repo.ingest(listing, ['company_blocked'])
        self.assertEqual(self.store.get_job(row_id)['legacy_status'], 'filtered')
        self.assertEqual(self.store.get_job(row_id)['legacy_score'], 90)

    def test_space_takeover_stops_all_sources(self):
        from job_agent.browser.base import SpaceUnavailable
        self.browser.unavailable.add(self.settings.task_space_name)
        bad, good = Source(), Source('liepin')
        result = self.run_collect([bad, good])
        self.assertTrue(result['stopped'])
        self.assertFalse(bad.calls + good.calls)

    def test_detail_error_keeps_listing_and_stops_only_platform(self):
        from job_agent.browser.base import RiskControl
        bad, good = Source(), Source('liepin')
        def fail(*a):
            raise RiskControl('risk')
        bad.detail = fail
        result = self.run_collect([bad, good])
        self.assertEqual(result['failed'], 1)
        self.assertEqual(len(bad.calls), 3)
        self.assertEqual(len(good.calls), 3)
        self.assertEqual(self.store.list_jobs(platform='boss')[0]['jd'], '')
        self.assertEqual(len(self.store.list_jobs(platform='boss')), 2)

    def test_completed_queries_do_not_starve_unfinished_query_next_day(self):
        limited = self.settings.model_copy(deep=True)
        limited.keywords = ['AI', 'Agent']
        limited.platforms['boss'].daily_page_limit = 4
        self.run_collect([Source()], limited)
        self.clock[0] += 86400
        source = Source()
        self.run_collect([source], limited)
        self.assertEqual((source.calls[0].keyword, source.calls[0].page), ('Agent', 2))


class RuntimeCollectTest(unittest.TestCase):
    def test_dry_run_never_uses_live_browser_or_production_db(self):
        import os
        from unittest.mock import patch
        from job_agent.collect.runtime import collect_once
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'JOB_AGENT_HOME': home}), \
                patch('job_agent.browser.ego.EgoBrowser', side_effect=AssertionError('live browser')), \
                patch('job_agent.notify.send_one', side_effect=AssertionError('notification')):
            Path(home, 'config.yaml').write_text('collect:\n  keywords: [AI]\n  cities: [苏州]\n')
            result = collect_once(['boss'], dry_run=True)
            self.assertEqual(result['failed'], 0)
            self.assertFalse(Path(home, 'jobs.sqlite3').exists())
            with Store(Path(home, 'collect-dry-run.sqlite3'), dry_run=True) as store:
                self.assertEqual(len(store.list_jobs()), 1)

    def test_telegram_alert_all_enabled_channels(self):
        from unittest.mock import patch
        from job_agent.collect.runtime import telegram_alert
        config = Settings(notify={'enabled': True, 'channels': {
            'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'},
            'off': {'type': 'telegram', 'enabled': False},
            'web': {'type': 'webhook', 'enabled': True}}})
        # Receipts live in JOB_AGENT_HOME. A private directory keeps a second
        # suite run from treating this alert as already sent.
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'JOB_AGENT_HOME': home}), \
                patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            telegram_alert(config, 'boss', 'browser_error')
            self.assertEqual(send.call_count, 2)  # telegram + webhook; disabled skipped

    def test_service_launch_and_status_do_not_access_browser(self):
        import os
        from unittest.mock import patch
        from job_agent.service.collection import start_collection, collection_status
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'JOB_AGENT_HOME': home}):
            Path(home, 'config.yaml').write_text('collect:\n  platforms:\n    boss:\n      enabled: true\n')
            self.assertFalse(collection_status()['running'])
            with patch('job_agent.service.collection.subprocess.Popen') as popen:
                popen.return_value.pid = 42
                result = start_collection(['boss'])
                self.assertEqual(result['pid'], 42)
                self.assertIn('--once', popen.call_args.args[0])


class FilterCollectTest(unittest.TestCase):
    def test_monthly_annual_and_unknown_salary(self):
        from job_agent.collect.filters import salary_lower_k
        for raw, expected in [('15-24K·14薪',15), ('0.7-1.2万/月',7), ('12-24万/年',10),
                              ('7000-9000元/月',7), ('面议',None), ('300元/天',None), ('50元/小时',None)]:
            with self.subTest(raw=raw):
                self.assertEqual(salary_lower_k(raw), expected)

    def test_registry_factory_does_not_receive_incompatible_arguments(self):
        from unittest.mock import patch
        from job_agent.collect.runtime import create_sources
        from job_agent.platforms import registry
        source = Source()
        with patch.object(registry, 'create_sources', create=True, return_value={'boss':source}) as factory:
            sources = create_sources(FakeBrowser(), CollectSettings(), ['boss','liepin'])
            factory.assert_called_once_with()
            self.assertIs(sources[0], source)
            self.assertEqual(sources[1].platform, 'liepin')

class DailyOpsBudgetTest(unittest.TestCase):
    setUp = CollectTest.setUp
    run_collect = CollectTest.run_collect
    def test_production_budget_lists_complete_before_detail_budget_ends(self):
        cfg=self.settings.model_copy(deep=True)
        cfg.platform_timeout_seconds=600
        cfg.details_per_page=30
        cfg.platforms={'boss':cfg.platforms['boss']}
        cfg.platforms['boss'].daily_page_limit=2
        cfg.interval_seconds=(45,120)
        cfg.platforms['boss'].rate.interval_seconds=(45,120)
        source=Source()
        def search(space,query):
            source.calls.append(query)
            return [JobListing('boss',str(query.page*100+i),'https://example.test/'+str(i),'公司','AI工程师',salary='10-20K') for i in range(30)]
        source.search=search
        source.detail=lambda space,listing: (source.details.append(listing.platform_job_id) or 'JD')
        result=self.run_collect([source],cfg)
        stats=result['platforms']['boss']
        self.assertEqual(stats['pages'],2)
        self.assertEqual(stats['jobs'],60)
        self.assertNotIn('error',stats)
        self.assertTrue(stats['budget_exhausted'])
        self.assertLess(stats['details'],60)
        self.assertEqual(self.repo.next_page('boss','AI','苏州'),3)

    def test_setup_budget_warning_for_impossible_page(self):
        cfg=self.settings.model_copy(deep=True)
        cfg.platform_timeout_seconds=600
        cfg.platforms['boss'].rate.interval_seconds=(45,120)
        warnings=cfg.budget_warnings()
        self.assertTrue(any('boss' in w and '600' in w for w in warnings))

    def test_jd_backlog_survives_budget_and_restart_without_replaying_lists(self):
        cfg=self.settings.model_copy(deep=True)
        cfg.platforms={'boss':cfg.platforms['boss']}
        cfg.platforms['boss'].daily_page_limit=1
        source=Source()
        source.detail=lambda *args: (_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):self.run_collect([source],cfg)
        self.assertEqual(self.repo.next_page('boss','AI','苏州'),2)
        self.store.close()
        self.store=Store(self.path);self.addCleanup(self.store.close)
        self.repo=CollectionRepository(self.store)
        source=Source()
        self.run_collect([source],cfg)
        self.assertEqual(source.calls,[])
        self.assertEqual(source.details,['1'])
        self.assertEqual(self.store.get_job(1)['jd'],'JD正文')

    def test_lists_reserve_rate_quota_for_details_even_with_auto_timeout(self):
        from job_agent.engine.rate import RateLimiter
        from job_agent.store.automation import AutomationRepository
        cfg=self.settings.model_copy(deep=True)
        cfg.platforms={'boss':cfg.platforms['boss']}
        cfg.platforms['boss'].daily_page_limit=10
        cfg.platforms['boss'].rate.daily_limit=6
        cfg.platforms['boss'].rate.hourly_limit=6
        cfg.platforms['boss'].rate.allowed_hours=('00:00','23:59')
        source=Source()
        def search(space,query):
            source.calls.append(query)
            return [JobListing('boss',str(query.page),'https://example.test/'+str(query.page),'公司','AI工程师',salary='10-20K')]
        source.search=search
        def sleep(delay):self.clock[0]+=delay
        limiter=RateLimiter(AutomationRepository(self.store),clock=lambda:self.clock[0],sleep=sleep,seed=42)
        result=Collector(self.browser,[source],self.repo,cfg,clock=lambda:self.clock[0],sleep=sleep,limiter=limiter,seed=42).run()
        self.assertEqual(len(source.calls),3)
        self.assertEqual(result['platforms']['boss']['details'],3)
        self.assertTrue(result['platforms']['boss']['lists_deferred'])


class DetailBudgetTest(unittest.TestCase):
    setUp = CollectTest.setUp
    run_collect = CollectTest.run_collect

    def config(self, details=1, pages=1):
        cfg = self.settings.model_copy(deep=True)
        cfg.platforms = {'boss': cfg.platforms['boss']}
        cfg.platforms['boss'].daily_page_limit = pages
        cfg.details_per_page = details
        return cfg

    def listing(self, identity, title='AI'):
        return JobListing('boss', identity, 'https://example.test/' + identity,
                          'Example', title, salary='10-20K', hr_name='Recruiter')

    def source(self, pages):
        source = Source()
        def search(space, query):
            source.calls.append(query)
            return pages.get(query.page, [])
        source.search = search
        return source

    def test_single_page_caps_filtering_and_duplicates(self):
        for cap in (0, 1, 2, 5):
            with self.subTest(cap=cap):
                # Separate platform day/cursors for every case.
                self.store.connection.execute('DELETE FROM collection_cursors')
                self.store.connection.execute('DELETE FROM collection_usage')
                self.store.connection.execute('DELETE FROM collection_filters')
                self.store.connection.execute('DELETE FROM jobs')
                source = self.source({1: [self.listing('filtered', '销售'),
                    self.listing('a'), self.listing('a'), self.listing('b'), self.listing('c')]})
                stats = self.run_collect([source], self.config(cap))['platforms']['boss']
                self.assertEqual(source.details, ['a', 'b', 'c'][:cap])
                self.assertEqual(stats['detail_budget']['cycle_limit'], cap)

    def test_multiple_pages_overlap_and_backlog_only_restart(self):
        cfg = self.config(pages=2)
        self.repo.ingest(self.listing('old'), [])
        source = self.source({1: [self.listing('a'), self.listing('b')],
                              2: [self.listing('a'), self.listing('c')]})
        self.run_collect([source], cfg)
        self.assertEqual(source.details, ['a', 'c'])
        self.assertEqual(self.repo.next_page('boss', 'AI', '苏州'), 3)
        self.store.close()
        self.store = Store(self.path); self.addCleanup(self.store.close)
        self.repo = CollectionRepository(self.store)
        source = self.source({})
        self.run_collect([source], cfg)
        self.assertEqual(source.calls, [])
        self.assertEqual(set(source.details), {'b', 'old'})
        self.assertTrue(all(job['jd'] for job in self.store.list_jobs()))

    def test_new_candidates_precede_old_backlog_and_refresh_keeps_filters(self):
        cfg = self.config(pages=3)
        cfg.refresh_daily = True
        self.repo.ingest(self.listing('old'), [])
        source = self.source({1: [self.listing('filtered', '销售'), self.listing('a')]})
        self.run_collect([source], cfg)
        self.assertEqual(source.details, ['filtered', 'old'])
        # The unselected current row becomes durable backlog on the next run.
        source = self.source({})
        self.run_collect([source], cfg)
        self.assertEqual(source.calls, [])
        self.assertEqual(source.details, ['a'])

    def test_search_steps_and_details_share_persistent_smaller_limit(self):
        from job_agent.engine.rate import RateLimiter
        from job_agent.store.automation import AutomationRepository
        for quota in (3, 4):
            with self.subTest(quota=quota):
                cfg = self.config(details=3, pages=10)
                cfg.platforms['boss'].rate.daily_limit = quota
                cfg.platforms['boss'].rate.hourly_limit = 20
                cfg.platforms['boss'].rate.allowed_hours = ('00:00', '23:59')
                source = self.source({1: [self.listing(str(quota) + str(i)) for i in range(3)]})
                def search_steps(space, query):
                    yield
                    return source.search(space, query)
                source.search_steps = search_steps
                self.clock[0] += 86400
                repo = AutomationRepository(self.store)
                def sleep(delay): self.clock[0] += delay
                limiter = RateLimiter(repo, clock=lambda: self.clock[0], sleep=sleep, seed=42)
                previous = len(repo.operations('boss', 'collect'))
                stats = Collector(self.browser, [source], self.repo, cfg,
                    clock=lambda: self.clock[0], sleep=sleep, limiter=limiter).run()['platforms']['boss']
                self.assertEqual(len(source.calls), 1)
                self.assertEqual(len(source.details), quota - 2)
                self.assertEqual(stats['operations'], quota)
                self.assertEqual(len(repo.operations('boss', 'collect')) - previous, quota)
                # Recreate the limiter; the same day's reserved quota still blocks I/O.
                before = len(source.details)
                limiter = RateLimiter(AutomationRepository(self.store), clock=lambda: self.clock[0])
                Collector(self.browser, [source], self.repo, cfg,
                    clock=lambda: self.clock[0], sleep=sleep, limiter=limiter).run()
                self.assertEqual(len(source.details), before)

    def test_backlog_and_empty_details_spend_same_total_cap(self):
        for i in range(5): self.repo.ingest(self.listing('old' + str(i)), [])
        source = self.source({1: [self.listing('new'), self.listing('later')]})
        source.detail = lambda space, row: (source.details.append(row.platform_job_id) or '')
        cfg = self.config(pages=3)
        cfg.refresh_daily = True
        stats = self.run_collect([source], cfg)['platforms']['boss']
        self.assertEqual(source.details, ['new', 'old4', 'old3'])
        self.assertEqual(stats['details_selected'], 3)
        self.assertEqual(stats['details'], 0)
        cfg.platforms['boss'].daily_page_limit = 0
        source = self.source({})
        self.run_collect([source], cfg)
        self.assertEqual(source.calls + source.details, [])

    def test_check_exposes_same_budget_without_platform_access(self):
        from job_agent.service.collection import check_collection
        cfg = Settings(collect=self.config(details=2, pages=3))
        with patch('job_agent.service.collection.load_config', return_value=cfg):
            budget = check_collection(['boss'])['detail_budgets']['boss']
        self.assertEqual(budget, {'per_page': 2, 'cycle_limit': 6, 'backlog_only_limit': 6})


class CollectionDetailLimitTest(unittest.TestCase):
    setUp = CollectTest.setUp
    run_collect = CollectTest.run_collect

    def test_detail_limit_applies_to_each_page_after_filtering_and_dedup(self):
        class ManyRows(Source):
            def search(self, space, query):
                self.calls.append(query)
                if query.page > 2:
                    return []
                def listing(identity, salary='10-20K'):
                    return JobListing('boss', identity, 'https://example.test/'+identity,
                                      '公司', 'AI工程师', salary=salary)
                rows = [listing(f'{query.page}-filtered', '1-2K')]
                rows += [listing(f'{query.page}-{i}') for i in range(3)]
                return rows[:2] + [rows[1]] + rows[2:]

        for limit in (0, 1, 2):
            with self.subTest(limit=limit):
                self.store.connection.execute('DELETE FROM collection_filters')
                self.store.connection.execute('DELETE FROM jobs')
                self.store.connection.execute('DELETE FROM collection_cursors')
                self.settings.details_per_page = limit
                source = ManyRows()
                result = self.run_collect([source])
                self.assertEqual(source.details,
                                 [f'{page}-{i}' for page in (1, 2) for i in range(limit)])
                self.assertEqual(result['platforms']['boss']['details'], 2*limit)
                self.assertEqual(len(self.store.list_jobs()), 8)

    def test_starter_nowcoder_can_search_and_fetch_one_detail_with_real_limiter(self):
        import yaml
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from job_agent.engine.rate import RateLimiter
        from job_agent.store.automation import AutomationRepository
        from job_agent.platforms.nowcoder.search import NowcoderJobSource

        class TwoStepSource(Source):
            platform = 'nowcoder'
            search_page_cost = staticmethod(NowcoderJobSource.search_page_cost)
            def __init__(self):
                super().__init__('nowcoder')
            def search_steps(self, space, query):
                self.calls.append(('navigate', query))
                yield
                self.calls.append(('submit', query))
                return [JobListing('nowcoder', str(i), 'https://example.test/'+str(i),
                                   '公司', '软件开发工程师', salary='10-20K') for i in range(3)]

        raw = yaml.safe_load((Path(__file__).resolve().parents[2]/'examples/mac-starter.yaml').read_text())
        cfg = Settings.model_validate(raw).collect
        self.assertIn('nowcoder', cfg.platforms, 'starter needs an explicit small Nowcoder budget')
        cfg.platforms['nowcoder'].enabled = True
        self.clock[0] = datetime(2026, 11, 29, 10, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
        rates = AutomationRepository(self.store)
        limiter = RateLimiter(rates, clock=lambda:self.clock[0], seed=1)
        def advance(seconds):
            self.clock[0] += seconds
        source = TwoStepSource()
        result = Collector(self.browser, [source], self.repo, cfg, clock=lambda:self.clock[0],
                           sleep=advance, limiter=limiter, seed=1).run()
        self.assertEqual([action for action, _ in source.calls], ['navigate', 'submit'])
        self.assertEqual(source.details, ['0'])
        self.assertEqual(result['platforms']['nowcoder']['details'], 1)
        self.assertEqual(self.store.get_job(1)['jd'], 'JD正文')
        times = rates.operations('nowcoder', 'collect')
        self.assertEqual(len(times), 3)
        self.assertTrue(all(120 <= b-a <= 240.25 for a,b in zip(times,times[1:])))
        # Neither rerunning nor the new per-page cap bypasses the persisted budget.
        deferred = Collector(self.browser, [source], self.repo, cfg, clock=lambda:self.clock[0],
                             sleep=advance, limiter=limiter, seed=1).run()
        self.assertEqual(deferred['platforms']['nowcoder']['error'], 'daily_limit')
        self.assertEqual(len(rates.operations('nowcoder', 'collect')), 3)
        self.assertEqual(source.details, ['0'])

    def test_detail_cap_does_not_override_explicit_daily_or_hourly_quota(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from job_agent.engine.rate import RateLimiter
        from job_agent.store.automation import AutomationRepository
        from job_agent.config.rate import RatePolicy
        rates = AutomationRepository(self.store)
        for reason in ('daily_limit', 'hourly_limit'):
            with self.subTest(reason=reason):
                self.store.connection.execute('DELETE FROM collection_cursors')
                self.store.connection.execute('DELETE FROM operation_rate')
                self.store.connection.execute('DELETE FROM operation_rate_state')
                self.clock[0] = datetime(2026, 11, 29, 10, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
                policy = {'daily_limit': 10, 'hourly_limit': 10, reason: 1}
                self.settings.platforms['boss'].rate = RatePolicy(**policy)
                self.settings.details_per_page = 2
                limiter = RateLimiter(rates, clock=lambda:self.clock[0], seed=1)
                source = Source()
                result = Collector(self.browser, [source], self.repo, self.settings,
                                   clock=lambda:self.clock[0], limiter=limiter, seed=1).run()
                self.assertEqual(result['platforms']['boss']['error'], reason)
                self.assertEqual(source.details, [])
                self.assertEqual(len(source.calls), 1)
                self.assertEqual(len(rates.operations('boss', 'collect')), 1)
