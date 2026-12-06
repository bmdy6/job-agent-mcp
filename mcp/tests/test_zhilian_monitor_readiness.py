"""Synthetic readiness failures must stay distinct and never advance a cursor."""
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.base import FakePage, FakeSpace
from job_agent.monitor.delta import ConversationCursor
from job_agent.monitor.repository import ingest
from job_agent.observability import error_details
from job_agent.platforms.zhilian import pages
from job_agent.platforms.zhilian.replies import ReplySource
from job_agent.store import Store


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(self.temp.name + '/jobs.sqlite3')
        self.addCleanup(self.store.close)
        self.row = dict(sessionId='synthetic-session', jobNumber='synthetic-job',
                        sendTime=1796023200000, text='PRIVATE preview', unreadCount=1)

    def message(self, *, session='synthetic-session', job='synthetic-job', offset=0):
        return dict(session=dict(sessionId=session, jobNumber=job),
                    msg=dict(idServer='synthetic-message', time=self.row['sendTime'] + offset,
                             type='text', fromMe=False, flow='in', body='PRIVATE body'))

    def page(self, messages):
        return FakePage('test', {'zhilian.state': {}, 'zhilian.list': {'rows': [self.row]},
            'zhilian.select_session': True, 'zhilian.messages': {'messages': messages}})

    def test_readiness_failures_have_safe_specific_stages_and_preserve_cursor(self):
        cases = [([], 'message_projection_empty'),
                 ([self.message(session='PRIVATE session')], 'message_identity'),
                 ([self.message(job='PRIVATE job')], 'message_identity'),
                 ([self.message(offset=-1000)], 'message_freshness')]
        for messages, stage in cases:
            with self.subTest(stage=stage, messages=len(messages)):
                cursor = ConversationCursor(self.store, 'zhilian', 48)
                page = self.page(messages)
                with patch('job_agent.platforms.zhilian.replies.time.sleep'), \
                     self.assertRaises(pages.PlatformStateError) as raised:
                    ReplySource().fetch(FakeSpace('test', pages=[page]), cursor=cursor)
                details = error_details(raised.exception, platform='zhilian', stage='fetch')
                self.assertEqual(details['stage'], stage)
                self.assertEqual(details['reason_code'], 'receipt_unknown')
                self.assertNotIn('PRIVATE', str(details))
                self.assertEqual(cursor.pending, {})
                self.assertIsNone(self.store.monitor_baseline('zhilian'))
                self.assertEqual(self.store.monitor_conversations('zhilian'), {})
                self.assertEqual(self.store.list_replies(), [])
                self.assertTrue(page.closed)
                self.assertFalse(any(a[0] in {'fill', 'press'} for a in page.actions))

    def test_transient_stale_projection_recovers_within_existing_wait(self):
        owner = self
        class LoadingPage(FakePage):
            reads = 0
            def evaluate(self, script):
                if 'zhilian.messages' in script:
                    self.reads += 1
                    return {'messages': [owner.message(offset=-1000 if self.reads == 1 else 0)]}
                return super().evaluate(script)
        page = LoadingPage('test', self.page([]).responses)
        cursor = ConversationCursor(self.store, 'zhilian', 48)
        with patch('job_agent.platforms.zhilian.replies.time.sleep'):
            events = ReplySource().fetch(FakeSpace('test', pages=[page]), cursor=cursor)
        self.assertEqual(len(events), 1)
        self.assertEqual(page.reads, 2)
        ingest(self.store, 'zhilian', events, cursor=cursor)
        self.assertIn(self.row['sessionId'], self.store.monitor_conversations('zhilian'))
        self.assertTrue(page.closed)

    def test_login_and_risk_keep_original_stop_codes(self):
        for state, code in [({'login_required': True}, 'login_required'), ({'risk': True}, 'risk_control')]:
            with self.subTest(code=code):
                page = self.page([])
                page.responses['zhilian.state'] = state
                with self.assertRaises(pages.PlatformStateError) as raised:
                    ReplySource().fetch(FakeSpace('test', pages=[page]))
                self.assertEqual(raised.exception.code, code)
                self.assertTrue(page.closed)
                self.assertFalse(any(a[0].startswith('click') for a in page.actions))
