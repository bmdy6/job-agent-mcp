"""Regression checks for bounded projections and collection-scoped scroll state."""
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.base import BrowserError, FakePage, FakeSpace
from job_agent.engine.models import Job
from job_agent.platforms.base import SearchQuery
from job_agent.store.delivery import SQLiteDeliveryStore
from job_agent.service.read_tools import jobs_from


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SQLiteDeliveryStore(Path(temp.name) / 'jobs.sqlite3')
        self.addCleanup(self.store.close)

    def test_batch_reads_scale_with_batches_and_refresh_between_calls(self):
        store = self.store
        jobs = [Job('boss', str(i), 'https://example.test/' + str(i)) for i in range(20)]
        token = store.create_batch(jobs, {'boss': 'hello'}, '', {})
        store.confirm_batch(token)
        statements = []
        store.connection.set_trace_callback(statements.append)
        self.assertEqual([r.job for r in store.records()], jobs)
        self.assertEqual(sum('SELECT * FROM batches' in s for s in statements), 1)
        statements.clear()
        self.assertEqual(store.execution_jobs(token), jobs)
        self.assertEqual(len(statements), 2)
        statements.clear()
        store.records()
        self.assertEqual(sum('SELECT * FROM batches' in s for s in statements), 1)
        store.connection.execute('DELETE FROM delivery_queue WHERE job_id=(SELECT MIN(id) FROM jobs)')
        self.assertEqual(store.execution_jobs(token), jobs[1:])

    def test_targeted_projection_matches_population_without_scans(self):
        store = self.store
        ids = [store.upsert_job(platform='boss', platform_job_id=str(i), legacy_status=status,
                               legacy_score=80, legacy_score_reason='why')
               for i, status in enumerate((None, 'pending', 'sent', 'filtered', 'rejected'))]
        store.record_delivery(ids[0], status='sent')
        store.add_reply(ids[0], message_id='in', direction='inbound', body='hi', chat_url='chat')
        store.record_delivery(ids[1], status='sent', kind='reconcile', reason_code='resume_sent')
        store.add_reply(ids[2], message_id='history', direction='inbound', body='old', id_origin='source_history')
        store.connection.execute("INSERT INTO scoring_runs VALUES('r','completed','today',NULL,'model','tier','hash','{}',1)")
        store.connection.execute("INSERT INTO job_scores VALUES(?, 'r', 95, 'native', 'today', 'model', 'tier', 'hash')", (ids[3],))
        expected = jobs_from(store)
        with patch.object(store, 'list_jobs', side_effect=AssertionError('population scan')), \
                patch('job_agent.store.scoring.scores', side_effect=AssertionError('score scan')):
            for row in expected:
                self.assertEqual(jobs_from(store, row['id']), [row])
            self.assertEqual(jobs_from(store, '0001'), [])
            self.assertEqual(jobs_from(store, 'absent'), [])
            store.connection.execute('UPDATE jobs SET deleted_at=? WHERE id=?', ('today', ids[0]))
            self.assertEqual(jobs_from(store, ids[0]), [])


class ScrollSessionTests(unittest.TestCase):
    def exercise(self, platform, fail=False, start=1):
        module = importlib.import_module(f'job_agent.platforms.{platform}.search')
        pages = importlib.import_module(f'job_agent.platforms.{platform}.pages')
        fixture = json.loads((Path(__file__).parent / f'fixtures/platforms/{platform}/search-list.json').read_text())
        def row(i):
            return {**fixture['rows'][0], 'id': str(i),
                    'url': pages.JOB_ORIGIN + pages.JOB_CANONICAL.format(jid=i)}
        class ScrollPage(FakePage):
            scrolls = 0
            def evaluate(self, js):
                self.actions.append(('evaluate', js))
                if js == pages.SCROLL_JS:
                    self.scrolls += 1
                    if fail:
                        raise BrowserError('scroll failed')
                    return None
                return dict(ready=True, has_more=True,
                            rows=[row(i) for i in range((self.scrolls+1)*pages.PAGE_SIZE)])
        page = ScrollPage('test')
        space = FakeSpace('test', pages=[page])
        source = module.JobSource()
        try:
            with source.search_session() as session, patch.object(module.time, 'sleep'):
                for number in range(start, start+3):
                    query = SearchQuery('AI', '上海', page=number)
                    self.assertEqual(session.search_page_cost(query), start if number == start else 1)
                    self.assertEqual(len(session.search(space, query)), pages.PAGE_SIZE)
                    self.assertFalse(page.closed)
        finally:
            self.assertTrue(page.closed)
        self.assertEqual(page.scrolls, start+1)
        self.assertEqual(sum(a[0] == 'goto' for a in page.actions), 1)

    def test_linear_scrolls_and_one_navigation(self):
        for platform in ('boss', 'zhilian'):
            with self.subTest(platform=platform):
                self.exercise(platform)

    def test_resumed_cursor_replays_once_then_reuses(self):
        for platform in ('boss', 'zhilian'):
            with self.subTest(platform=platform):
                self.exercise(platform, start=3)

    def test_error_always_closes(self):
        for platform in ('boss', 'zhilian'):
            module = importlib.import_module(f'job_agent.platforms.{platform}.search')
            page = FakePage('test', {'collect': {'risk': True}})
            with self.assertRaises(BrowserError):
                with module.JobSource().search_session() as session:
                    session.search(FakeSpace('test', pages=[page]), SearchQuery('AI', '上海'))
            self.assertTrue(page.closed)
            with self.assertRaises(BrowserError):
                self.exercise(platform, fail=True)

    def test_session_close_on_generator_cancellation(self):
        from job_agent.collect.runner import Collector
        class Source:
            from contextlib import contextmanager
            closed = False
            @contextmanager
            def search_session(self):
                try:
                    yield self
                finally:
                    self.closed = True
        collector = object.__new__(Collector)
        def pending(*args):
            yield
        collector._platform_pages = pending
        source = Source()
        gen = collector._platform(source, None, {})
        next(gen)
        gen.close()
        self.assertTrue(source.closed)
