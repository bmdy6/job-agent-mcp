"""Content-free diagnostics through ordinary readers and collection, offline only."""
import unittest
from unittest.mock import Mock, patch

from job_agent.browser.base import FakePage, FakeSpace, PageTimeout
from job_agent.platforms.base import SearchQuery
from job_agent.platforms.nowcoder import pages
from job_agent.platforms.nowcoder.search import NowcoderJobSource
from job_agent.platforms.zhilian import receipt_reader


def row(**changes):
    return dict(url='https://www.nowcoder.com/jobs/detail/1', title='AI engineer',
                company='Example', city='苏州', **changes)


class NowcoderReasons(unittest.TestCase):
    def test_first_exclusion_only_and_parser_return_unchanged(self):
        valid = row()
        items = [dict(valid, url='https://example.test/1', title=''),
                 dict(valid, company='', title='other'), dict(valid, title='other', city='北京'),
                 dict(valid, city='北京'), valid]
        data = dict(ready=True, items=items)
        counts = {'stale': 99}
        query = SearchQuery('AI', '苏州')
        actual = pages.parse_search(data, query, skip_reasons=counts)
        self.assertEqual(actual, pages.parse_search(data, query))
        self.assertEqual(counts, dict.fromkeys(pages.SEARCH_SKIP_REASONS, 1))
        self.assertEqual(sum(counts.values()), len(items)-len(actual))
        pages.parse_search(dict(ready=True, items=[]), query, skip_reasons=counts)
        self.assertEqual(counts, dict.fromkeys(pages.SEARCH_SKIP_REASONS, 0))
        nationwide = pages.parse_search(dict(ready=True, items=[dict(valid, city='北京')]),
                                       SearchQuery('AI', '全国'), skip_reasons=counts)
        self.assertEqual(len(nationwide), 1)
        self.assertEqual(sum(counts.values()), 0)

    def test_source_resets_after_success_empty_page_and_failure_without_extra_reads(self):
        source = NowcoderJobSource()
        for items in ([dict(row(), title='other')], [], [row()]):
            page = FakePage('synthetic', {'nowcoder.guard': {}, 'nowcoder.search_ready': True,
                                        'nowcoder.search */': dict(ready=True, items=items)})
            steps = source.search_steps(FakeSpace('test', pages=[page]), SearchQuery('AI','苏州'))
            next(steps)
            with self.assertRaises(StopIteration): next(steps)
            self.assertEqual(source.skipped_rows, int(bool(items) and items[0]['title']=='other'))
            self.assertEqual(sum(source.skip_reasons.values()), source.skipped_rows)
            self.assertTrue(page.closed)
            self.assertEqual(sum(a[0]=='goto' for a in page.actions), 1)
            self.assertEqual(sum(a[0]=='evaluate' for a in page.actions), 4)
        page = FakePage('failure', {'nowcoder.guard': {}, 'nowcoder.search_ready': False})
        steps = source.search_steps(FakeSpace('test', pages=[page]), SearchQuery('AI','苏州'))
        next(steps)
        with self.assertRaises(pages.Unverified): next(steps)
        self.assertEqual(source.skipped_rows, 0)
        self.assertEqual(sum(source.skip_reasons.values()), 0)
        self.assertTrue(page.closed)
        malformed = FakePage('malformed', {'nowcoder.guard': {}, 'nowcoder.search_ready': True,
                    'nowcoder.search */': dict(ready=True, items=[dict(row(), title='other'), None])})
        steps = source.search_steps(FakeSpace('test', pages=[malformed]), SearchQuery('AI','苏州'))
        next(steps)
        with self.assertRaises(pages.Unverified): next(steps)
        self.assertEqual(source.skipped_rows, 0)
        self.assertEqual(sum(source.skip_reasons.values()), 0)

    def test_ordinary_runner_reports_current_page_once_and_accumulates(self):
        from tests.test_collect import CollectTest
        from job_agent.config.collect import CollectSettings
        fixture = CollectTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        settings = CollectSettings(keywords=['AI', 'Agent', 'Python'], cities=['苏州'], fetch_jd=False,
                                   platforms={'nowcoder': {'enabled': True, 'daily_page_limit': 20}})
        source = NowcoderJobSource()
        # Every query remains page one; no unverified pagination or site operation.
        datasets = [[dict(row(), title='other')], [dict(row(), city='北京')], []]
        fake_pages = [FakePage(str(i), {'nowcoder.guard': {}, 'nowcoder.search_ready': True,
                      'nowcoder.search */': dict(ready=True, items=items)}) for i,items in enumerate(datasets)]
        # Match each query exactly except the intentional exclusion.
        fake_pages[1].responses['nowcoder.search */']['items'][0]['title'] = 'Agent'
        fixture.browser.spaces[settings.task_space_name] = FakeSpace('test', pages=fake_pages)
        with self.assertLogs('job_agent.collect.runner', level='INFO') as logs:
            result = fixture.run_collect([source], settings)['platforms']['nowcoder']
        records = [r for r in logs.records if r.msg.startswith('collection_page')]
        self.assertEqual(len(records), 3)
        self.assertEqual(result['skipped_rows'], 2)
        self.assertEqual(sum(result['skip_reasons'].values()), 2)
        self.assertEqual(result['skip_reasons']['keyword_mismatch'], 1)
        self.assertEqual(result['skip_reasons']['city_mismatch'], 1)
        self.assertIn('skipped_rows=0', records[-1].getMessage())
        self.assertNotIn('Example', '\n'.join(logs.output))

    def test_old_sources_have_no_new_required_interface(self):
        from tests.test_collect import CollectTest, Source
        from job_agent.config.collect import CollectSettings
        fixture = CollectTest(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        settings = CollectSettings(keywords=['AI'], cities=['苏州'], fetch_jd=False,
                                   platforms={'nowcoder': {'enabled': True, 'daily_page_limit': 20}})
        result = fixture.run_collect([Source('nowcoder')], settings)['platforms']['nowcoder']
        self.assertNotIn('skip_reasons', result)
        self.assertEqual(result['skipped_rows'], 0)


class GenericSourceReasons(unittest.TestCase):
    def test_optional_projection_accepts_only_complete_nonnegative_integer_counts(self):
        from types import SimpleNamespace
        from job_agent.platforms.base import SEARCH_SKIP_REASONS, search_skip_counts
        valid = dict.fromkeys(SEARCH_SKIP_REASONS, 0)
        valid['city_mismatch'] = 2
        source = SimpleNamespace(skipped_rows=2, skip_reasons=valid)
        self.assertEqual(search_skip_counts(source), valid)
        self.assertIsNot(search_skip_counts(source), valid)
        for counts, total in [(None, 0), ({}, 0), ({**valid, 'private text': 1}, 3),
                              ({**valid, 'city_mismatch': True}, 1),
                              ({**valid, 'city_mismatch': -1}, -1),
                              ({**valid, 'city_mismatch': 2.0}, 2),
                              (valid, 3), (valid, True), (valid, None)]:
            with self.subTest(total=total, counts=counts):
                self.assertIsNone(search_skip_counts(SimpleNamespace(skip_reasons=counts, skipped_rows=total)))
        self.assertIsNone(search_skip_counts(SimpleNamespace()))

    def test_generic_runner_and_legacy_or_invalid_diagnostics(self):
        from tests.test_collect import CollectTest, Source
        from job_agent.config.collect import CollectSettings
        from job_agent.platforms.base import SEARCH_SKIP_REASONS
        for mode in ('valid', 'legacy', 'invalid'):
            with self.subTest(mode=mode):
                fixture = CollectTest(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
                settings = CollectSettings(keywords=['AI'], cities=['苏州'], fetch_jd=False,
                        platforms={'boss': {'enabled': True, 'daily_page_limit': 20}})
                source = Source('boss')
                search = source.search
                def projected(space, query):
                    rows = search(space, query)
                    source.skipped_rows = int(bool(rows))
                    if mode != 'legacy':
                        source.skip_reasons = dict.fromkeys(SEARCH_SKIP_REASONS, 0)
                        source.skip_reasons['city_mismatch'] = source.skipped_rows
                        if mode == 'invalid': source.skip_reasons['private text'] = 1
                    return rows
                source.search = projected
                if mode == 'valid':
                    with self.assertLogs('job_agent.collect.runner', level='INFO') as logs:
                        result = fixture.run_collect([source], settings)['platforms']['boss']
                    records = [r for r in logs.records if r.msg.startswith('collection_page')]
                    self.assertEqual(len(records), 3)
                    self.assertIn('platform=boss', records[0].getMessage())
                    self.assertIn('skipped_rows=0', records[-1].getMessage())
                    self.assertEqual(result['skip_reasons']['city_mismatch'], 2)
                else:
                    with self.assertNoLogs('job_agent.collect.runner', level='INFO'):
                        result = fixture.run_collect([source], settings)['platforms']['boss']
                    self.assertNotIn('skip_reasons', result)
                self.assertEqual(result['skipped_rows'], 2)


class ZhilianReasons(unittest.TestCase):
    job = dict(platform_job_id='J1', greeting='synthetic exact text', attempted_at=1795744800)

    def read(self, listing, *, selection=True, message=None, timeout=None, state=None):
        page = Mock()
        sleep = Mock()
        def evaluate(script):
            if 'zhilian.list' in script:
                if timeout == 'list': raise PageTimeout('private source text')
                return dict(rows=listing)
            if 'select_existing_session' in script:
                if timeout == 'selection': raise PageTimeout('private source text')
                return selection
            if 'zhilian.messages' in script:
                if timeout == 'message': raise PageTimeout('private source text')
                return dict(messages=message or [])
            return state or {}
        page.evaluate.side_effect = evaluate
        space = Mock(); space.new_page.return_value = page
        with self.assertLogs(receipt_reader.log, level='INFO') as logs:
            try:
                result = receipt_reader.read_greeting(space, self.job, sleep=sleep,
                                                     clock=lambda: 1795744900)
            except PageTimeout:
                result = 'timeout'
        page.close.assert_called_once()
        if not listing or (listing and not listing[0].get('sessionId')):
            self.assertEqual(sleep.call_count, 32)
        if listing and selection and not timeout and message is not None:
            self.assertEqual(sleep.call_count, 32)
        self.assertTrue(all(call.args == (.25,) for call in sleep.call_args_list))
        self.assertEqual(len(logs.records), 1)
        text = logs.records[0].getMessage()
        for private in ('private source text', self.job['greeting'], 'J1', 'S1'):
            self.assertNotIn(private, text)
        return result, logs.records[0].receipt_stage

    def test_list_selection_message_and_actual_timeouts_are_distinct(self):
        unique = [dict(jobNumber='J1', sessionId='S1')]
        for rows in ([], unique*2, [dict(jobNumber='J1')]):
            self.assertEqual(self.read(rows), (False, 'greeting_current_list_no_unique_session'))
        self.assertEqual(self.read(unique, selection=False), (False,'greeting_selection_unconfirmed'))
        self.assertEqual(self.read(unique), (False,'greeting_exact_outgoing_message_time_unconfirmed'))
        for location,stage in [('list','greeting_list'), ('selection','greeting_selection'),
                               ('message','greeting_exact_outgoing_message_time')]:
            self.assertEqual(self.read(unique, timeout=location), ('timeout', stage+'_timeout'))

    def test_exact_message_identity_text_time_direction_and_state_remain_required(self):
        unique = [dict(jobNumber='J1', sessionId='S1')]
        msg = dict(idServer='M1', time=1795744801, fromMe=True, flow='out', type='text',
                   sendState='success', body=self.job['greeting'])
        for changes in (dict(time=1795744000), dict(body='partial'), dict(fromMe=False),
                        dict(sendState='pending'), dict(idServer='')):
            data = [dict(msg={**msg, **changes}, session=unique[0])]
            self.assertEqual(self.read(unique,message=data)[0], False)
        data = [dict(msg=msg, session=dict(jobNumber='J1',sessionId='other'))]
        self.assertEqual(self.read(unique,message=data)[0],False)
        page = Mock(); page.evaluate.side_effect = lambda script: (
            dict(rows=unique) if 'zhilian.list' in script else True if 'select_existing_session' in script
            else dict(messages=[dict(msg=msg,session=unique[0])]) if 'zhilian.messages' in script else {})
        space = Mock(); space.new_page.return_value = page
        with self.assertNoLogs(receipt_reader.log, level='INFO'):
            self.assertTrue(receipt_reader.read_greeting(space,self.job,sleep=lambda _: None,
                                                        clock=lambda:1795744900))
        page.close.assert_called_once()

    def test_security_errors_propagate_without_becoming_timeout_or_receipt_failure(self):
        from job_agent.platforms.zhilian import pages as zpages
        page = Mock(); page.evaluate.return_value = {'login_required': True}
        space = Mock(); space.new_page.return_value = page
        with self.assertNoLogs(receipt_reader.log, level='INFO'):
            with self.assertRaises(zpages.PlatformStateError):
                receipt_reader.read_greeting(space,self.job,sleep=lambda _:None)
        page.close.assert_called_once()

    def test_adapter_keeps_bool_application_evidence_and_ordinary_run_context(self):
        from tests.test_adapters_boss_zhilian import Adapters
        from job_agent.observability import run_scope, install_log_context
        helper = Adapters()
        adapter, _ = helper.make(helper.cases[1])
        self.addCleanup(adapter.close)
        adapter.send_greeting('synthetic exact text')
        install_log_context()
        def missing(*args):
            receipt_reader.diagnostic('greeting_current_list_no_unique_session')
            return False
        with patch.object(receipt_reader, 'read_application', return_value=1795744801), \
                patch.object(receipt_reader, 'read_greeting', side_effect=missing), \
                run_scope('delivery', run_id='synthetic-run', fresh=True), \
                self.assertLogs(receipt_reader.log, level='INFO') as logs:
            self.assertIs(adapter.confirm_receipt(), False)
        self.assertEqual(adapter.application_receipt_at, 1795744801)
        record = logs.records[0]
        self.assertEqual(record.run_id, 'synthetic-run')
        self.assertEqual(record.stage, 'application_confirmed_greeting_receipt')
        self.assertEqual(record.platform, 'zhilian')
        with patch.object(receipt_reader, 'read_application', side_effect=PageTimeout('private')), \
                self.assertLogs(receipt_reader.log, level='INFO') as logs:
            self.assertIs(adapter.confirm_receipt(),False)
        self.assertEqual(logs.records[0].receipt_stage, 'application_receipt_timeout')


class OperationalReceiptLogging(unittest.TestCase):
    def test_receipt_stage_reaches_daily_file_with_existing_run_id(self):
        import logging
        import tempfile
        from pathlib import Path
        from job_agent.logsetup import setup_logging
        from job_agent.observability import run_scope
        from tests.test_adapters_boss_zhilian import Adapters
        root = logging.getLogger()
        handlers, level, factory = root.handlers[:], root.level, logging.getLogRecordFactory()
        # Preserve the harness handlers: setup_logging normally closes them.
        root.handlers = []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = setup_logging('daily', home=Path(tmp), stderr_enabled=False)
                helper = Adapters()
                adapter, _ = helper.make(helper.cases[1])
                self.addCleanup(adapter.close)
                adapter.send_greeting('synthetic exact text')
                with run_scope('delivery', run_id='synthetic-run', platform='zhilian'):
                    with patch.object(receipt_reader, 'read_application', return_value=None):
                        self.assertFalse(adapter.confirm_receipt())
                    with patch.object(receipt_reader, 'read_application', return_value=1795744801), \
                         patch.object(receipt_reader, 'read_greeting', side_effect=PageTimeout('private text')):
                        self.assertFalse(adapter.confirm_receipt())
                    receipt_reader.diagnostic('greeting_list_timeout')
                for handler in root.handlers: handler.flush()
                text = path.read_text()
                self.assertIn('receipt_stage=application_receipt_unconfirmed', text)
                self.assertIn('receipt_stage=greeting_list_timeout', text)
                self.assertTrue(all('run_id=synthetic-run' in line for line in text.splitlines()))
                self.assertNotIn('private text', text)
                self.assertNotIn(ZhilianReasons.job['greeting'], text)
                self.assertEqual(adapter.application_receipt_at, 1795744801)
        finally:
            for handler in root.handlers: handler.close()
            root.handlers = handlers
            root.setLevel(level)
            logging.setLogRecordFactory(factory)
