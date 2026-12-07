import unittest
from job_agent.browser.base import FakePage, FakeSpace, RiskControl
from job_agent.platforms.base import SearchQuery, JobListing


class NewSources(unittest.TestCase):
    def test_nowcoder_filters_recommendations(self):
        from job_agent.platforms.nowcoder.pages import parse_search
        rows = [{'url':'https://www.nowcoder.com/jobs/detail/475028','title':'AI应用开发',
                 'company':'示例','salary':'11-15K','city':'苏州','education':'本科',
                 'experience':'2026届','activity':'HR今日在线'}]
        self.assertEqual(len(parse_search({'ready':True,'items':rows},SearchQuery('AI应用','苏州'))),1)
        for change in ({'city':'南京'},{'title':'测试工程师'},
                       {'url':'https://evil.example/jobs/detail/475028'}):
            self.assertEqual(parse_search({'ready':True,'items':[{**rows[0],**change}]},SearchQuery('AI应用','苏州')),[])

    def test_nowcoder_drift_is_error(self):
        from job_agent.platforms.nowcoder.pages import parse_search, Unverified
        with self.assertRaises(Unverified): parse_search(None,SearchQuery('AI','苏州'))
        with self.assertRaises(Unverified): parse_search({'ready':False,'items':[]},SearchQuery('AI','苏州'))
        with self.assertRaises(RiskControl): parse_search({'risk':True},SearchQuery('AI','苏州'))

    def test_nowcoder_nationwide_keeps_keyword_and_identity_filters(self):
        from job_agent.platforms.nowcoder.pages import parse_search
        row={'url':'https://www.nowcoder.com/jobs/detail/475028','title':'AI应用开发',
             'company':'示例','city':'南京/苏州','experience':'2026届'}
        data=lambda item: {'ready':True,'items':[item]}
        for city in ('全国','苏州','南京'):
            with self.subTest(city=city):
                result=parse_search(data(row),SearchQuery('AI应用',city))
                self.assertEqual([job.city for job in result],['南京/苏州'])
        self.assertEqual(parse_search(data(row),SearchQuery('AI应用','上海')),[])
        for change in ({'title':'测试工程师'},{'city':''},{'city':'   '},{'company':''},
                       {'company':'   '},{'title':'   '},
                       {'url':'https://evil.example/jobs/detail/475028'},
                       {'url':'https://www.nowcoder.com/jobs/detail/unknown'}):
            with self.subTest(change=change):
                self.assertEqual(parse_search(data({**row,**change}),SearchQuery('AI应用','全国')),[])

    def test_detail_rejects_wrong_identity(self):
        from job_agent.platforms.nowcoder.pages import parse_detail, Unverified
        listing=JobListing('nowcoder','1','https://www.nowcoder.com/jobs/detail/1','示例','AI')
        with self.assertRaises(Unverified):parse_detail({'url':'https://www.nowcoder.com/jobs/detail/2','jd':'完整职责'},listing)

if __name__=='__main__':unittest.main()

class NowcoderWiring(unittest.TestCase):
    def test_new_platform_defaults_disabled_and_conservative(self):
        from job_agent.config import Settings
        cfg=Settings()
        explicit=Settings.model_validate({'engine':{'platforms':{'nowcoder':{}}},'collect':{'platforms':{'nowcoder':{}}}})
        self.assertEqual(explicit.engine.platforms['nowcoder'].daily_limit,2)
        self.assertEqual(explicit.collect.platforms['nowcoder'].rate.hourly_limit,2)
        self.assertFalse(cfg.engine.platforms['nowcoder'].enabled)
        self.assertEqual(cfg.engine.platforms['nowcoder'].daily_limit,2)
        self.assertGreaterEqual(cfg.engine.platforms['nowcoder'].rate_policy().interval_seconds[0],120)
        self.assertFalse(cfg.collect.platforms['nowcoder'].enabled)
        self.assertNotIn('nowcoder',cfg.engine.monitor.platforms)

    def test_roster_empty_does_not_touch_cursor(self):
        from unittest.mock import Mock
        from job_agent.platforms.nowcoder.replies import ReplySource
        page=FakePage('p1',{'nowcoder.guard':{'logged_in':True},'nowcoder.roster':{
            'status':200,'code':0,'data':{'datas':[],'totalCount':0,'totalPage':0}}})
        cursor=Mock()
        self.assertEqual(ReplySource().fetch(FakeSpace('test',pages=[page]),cursor=cursor),[])
        self.assertEqual(cursor.mock_calls,[])
        self.assertTrue(page.closed)
        self.assertFalse(any(a[0]=='click' for a in page.actions))

    def test_invalid_conversation_is_never_acked_or_opened(self):
        from unittest.mock import Mock
        from job_agent.platforms.nowcoder.replies import ReplySource
        page=FakePage('p1',{'nowcoder.guard':{'logged_in':True},'nowcoder.roster':{
            'status':200,'code':0,'data':{'datas':[{'id':1}],'totalCount':1,'totalPage':1}}})
        cursor=Mock()
        with self.assertLogs('job_agent.platforms.nowcoder.replies',level='WARNING'):
            self.assertEqual(ReplySource().fetch(FakeSpace('test',pages=[page]),cursor=cursor),[])
        cursor.select.assert_not_called()
        cursor.acknowledge.assert_not_called()
        cursor.record_parse_failure.assert_called_once_with()
        cursor.filter_conversation.assert_called_once_with()
        self.assertFalse(any('nowcoder.messages' in str(a) for a in page.actions))
        self.assertTrue(page.closed)

    def test_search_uses_public_link_and_keeps_collection_pacing(self):
        from urllib.parse import parse_qs, urlsplit
        from job_agent.platforms.nowcoder.search import JobSource
        from job_agent.platforms.nowcoder.pages import Unverified

        query=SearchQuery('C++ & AI','苏州')
        for ready in (True, False):
            with self.subTest(ready=ready):
                page=FakePage('p1',{'nowcoder.guard':{},'nowcoder.search_ready':ready,
                                    'nowcoder.search */':{'ready':True,'items':[]}})
                source=JobSource()
                steps=source.search_steps(FakeSpace('test',pages=[page]),query)
                next(steps)
                route=urlsplit(page.url())
                self.assertEqual((route.hostname,route.path),('www.nowcoder.com','/jobs/school/jobs'))
                self.assertEqual(parse_qs(route.query),{'city':[query.city],'search':[query.keyword]})
                self.assertEqual([a[0] for a in page.actions],['goto','evaluate'])
                if ready:
                    with self.assertRaises(StopIteration) as done:next(steps)
                    self.assertEqual(done.exception.value,[])
                else:
                    with self.assertRaises(Unverified):next(steps)
                self.assertTrue(page.closed)
                self.assertFalse(any(a[0] in {'fill','press','click'} for a in page.actions))
                self.assertEqual(source.search_page_cost(query),2)

    def test_obscured_search_reads_only_after_the_link_filters_settle(self):
        import json
        import subprocess
        from job_agent.browser.base import BrowserError
        from job_agent.platforms.nowcoder.search import JobSource

        class ResultsPage(FakePage):
            settled = False
            read_after_settling = False

            def fill(self, selector, text, **kwargs):
                error = BrowserError('browser_fill_target_recheck')
                error.code = 'browser_fill_target_recheck'
                raise error

            def evaluate(self, js):
                if 'nowcoder.search */' in js:
                    self.read_after_settling = self.settled
                if 'nowcoder.search_ready' not in js:
                    return super().evaluate(js)
                # The result link opens before the component applies both filters.
                script = '''
const params = new URL(process.argv[1]).searchParams;
const requested = {searchValue: params.get('search'), city: [params.get('city')], isLoading: false};
const states = [{...requested, searchValue: ''}, {...requested, city: ['上海']},
                {...requested, city: [...requested.city, '上海']}, {...requested, isLoading: true}, requested];
let polls = 0;
globalThis.document = {querySelector: selector => selector === '.school-job-box'
    ? {__vue__: states[Math.min(polls, states.length - 1)]} : null};
globalThis.setTimeout = resume => { polls++; resume(); };
const ready = await (READINESS)();
console.log(JSON.stringify([ready, polls >= states.length - 1]));
'''.replace('READINESS', js)
                ready, self.settled = json.loads(subprocess.check_output(
                    ['node', '--input-type=module', '-e', script, self.url()], text=True, timeout=5))
                return ready

        page = ResultsPage('p1', {'nowcoder.guard': {}, 'nowcoder.search */': {'ready': True, 'items': []}})
        steps = JobSource().search_steps(FakeSpace('test', pages=[page]), SearchQuery('C++ & AI', '苏州'))
        next(steps)
        with self.assertRaises(StopIteration) as result:
            next(steps)
        self.assertEqual(result.exception.value, [])
        self.assertTrue(page.read_after_settling)
        self.assertTrue(page.closed)

    def test_source_cleanup_on_risk_and_query_failure(self):
        from job_agent.platforms.nowcoder.search import JobSource
        page=FakePage('p1',{'nowcoder.guard':{'risk':True}})
        steps=JobSource().search_steps(FakeSpace('test',pages=[page]),SearchQuery('AI','苏州'))
        with self.assertRaises(RiskControl):next(steps)
        self.assertTrue(page.closed)
        self.assertEqual(JobSource.search_page_cost(SearchQuery('AI','苏州',2)),2)
