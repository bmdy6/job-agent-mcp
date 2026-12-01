"""Offline source -> Store -> classification -> user adapter -> reopen acceptance.

Historical redacted structures are reused where present. Invitation text/status
and timestamps are synthetic. Nowcoder has only a synthetic API-contract sample.
No assertion below is evidence of a new live HR reply or a live notification.
"""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.base import FakeBrowser, FakePage, FakeSpace
from job_agent.config import Settings
from job_agent.monitor import Monitor
from job_agent.store import Store

FIXTURES = Path(__file__).parent / 'fixtures/platforms'
NOW = 1795484200
INVITATION = '邀请你明天下午三点参加线上面试，可以吗？'


def fixture(path):
    return json.loads((FIXTURES / path).read_text())


class FourPlatformClosureTests(unittest.TestCase):
    history = [('sent', '')]

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=self.temp.name,
                         CLOSURE_HOOK='https://notify.example.invalid/closure')
        env.start()
        self.addCleanup(env.stop)
        clock = patch('time.time', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        transport = patch('job_agent.notify.post', return_value={})
        self.post = transport.start()
        self.addCleanup(transport.stop)
        model = patch('job_agent.service.reply_classification.request_completion',
                      side_effect=AssertionError('Offline rule classification only'))
        model.start()
        self.addCleanup(model.stop)
        self.config = Settings.model_validate({
            'engine': {'monitor': {'platforms': ['boss', 'zhilian', '51job', 'nowcoder']}},
            'notify': {'enabled': True, 'channels': {'hook': {
                'type': 'webhook', 'enabled': True, 'url_env': 'CLOSURE_HOOK'}}}})
        self.store = Store()
        self.addCleanup(lambda: self.store.close())

    def poll(self, source, page):
        space = FakeSpace(self.config.engine.monitor.task_space_name, pages=[page])
        result = Monitor(FakeBrowser({space.name: space}), [source], self.store, self.config).poll_once()
        self.assertTrue(page.closed)
        self.assertFalse(any(action[0] in {'fill', 'press'} for action in page.actions))
        return result

    def close_loop(self, source, page_factory, job_id, *, status_only=False):
        job = self.store.upsert_job(platform=source.platform, platform_job_id=job_id,
                                    company='脱敏示例公司', title='脱敏示例岗位')
        for status, reason in self.history:
            self.store.record_delivery(job, status=status, reason_code=reason, kind='attempt')
        deliveries = self.store.list_deliveries()
        result = self.poll(source, page_factory())
        self.assertEqual(result['failed'], 0, result)
        self.assertEqual(result['added'], 1, result)
        self.assertEqual(result['sent'], 1, result)
        replies = self.store.list_replies()
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0]['occurred_at'].endswith('+00:00'))
        if status_only:
            self.assertEqual(replies[0]['classification_source'], 'excluded')
            self.assertEqual(replies[0]['classification'], 'other')
            self.assertEqual(replies[0]['id_origin'], 'application_status')
            self.assertIn('51job 状态：邀面试', self.post.call_args.args[1]['title'])
            self.assertIn('原站没有正文', self.post.call_args.args[1]['text'])
        else:
            self.assertEqual(replies[0]['classification'], 'interview')
            self.assertEqual(replies[0]['classification_source'], 'rule')
            self.assertIn('面试邀约（待确认）', self.post.call_args.args[1]['title'])
            self.assertIn(INVITATION, self.post.call_args.args[1]['text'])
        receipts = self.store.notifications()
        self.assertEqual([(n['kind'], n['channel'], n['status']) for n in receipts], [('reply', 'hook', 'sent')])
        self.post.reset_mock()
        self.store.close()
        self.store = Store()
        repeated = self.poll(source, page_factory())
        self.assertEqual(repeated['added'], 0, repeated)
        self.assertEqual(repeated['sent'], 0, repeated)
        self.assertEqual(repeated['failed'], 0, repeated)
        self.post.assert_not_called()
        self.assertEqual(len(self.store.list_replies()), 1)
        self.assertEqual(self.store.notifications()[0]['attempts'], 1)
        # Monitoring never converts uncertainty to success or records another send.
        self.assertEqual(self.store.list_deliveries(), deliveries)

    def test_boss_redacted_conversation_structure_with_synthetic_invitation(self):
        from job_agent.platforms.boss.replies import ReplySource
        row = fixture('boss/conversation-model.json')['rows'][0]
        # Historical DOM projection is retained; semantic text/time are test data.
        row.update(lastTS=(NOW-1)*1000, unreadCount=1)
        jid, sid, mid = row['encryptJobId'], row['uniqueId'], row['lastMsgId']
        def page():
            return FakePage('boss', {'boss.state': {}, 'boss.list': {'rows': [copy.deepcopy(row)]},
                'boss.select_session': True, 'boss.messages': {'current_job_id': jid,
                'current_conversation_id': sid, 'rows': [{'id': mid, 'job_id': jid,
                'conversation_id': sid, 'time': row['lastTS'], 'direction': 'incoming', 'body': INVITATION}]}})
        self.close_loop(ReplySource(), page, jid)

    def test_zhilian_redacted_message_model_with_synthetic_invitation(self):
        from job_agent.platforms.zhilian.replies import ReplySource
        messages = fixture('zhilian/chat-incoming.json')['messages']
        entry = copy.deepcopy(next(r for r in messages if r['msg']['type'] == 'text'))
        entry['msg'].update(body=INVITATION, content=INVITATION, time=(NOW-1)*1000)
        session = entry['session']
        row = dict(session, sendTime=(NOW-1)*1000, unreadCount=1, text=INVITATION)
        def page():
            return FakePage('zhilian', {'zhilian.state': {}, 'zhilian.list': {'rows': [copy.deepcopy(row)]},
                'zhilian.select_session': True, 'zhilian.messages': {'messages': [copy.deepcopy(entry)]}})
        self.close_loop(ReplySource(), page, session['jobNumber'])

    def test_job51_observed_application_structure_with_synthetic_interview_status(self):
        from job_agent.platforms.job51.replies import ReplySource
        from urllib.parse import parse_qs, urlsplit
        observed = fixture('job51/monitor-applications.json')['application_pages']
        row = copy.deepcopy(observed[0]['rows'][0])
        # Observed ms filter was empty. Inject a status to test semantics only.
        class Page(FakePage):
            def evaluate(self, js):
                q = parse_qs(urlsplit(self._url).query)
                tag = q.get('tagType', [''])[0]
                if tag in ('', 'all'):
                    return copy.deepcopy(observed[int(q.get('page', ['1'])[0])-1])
                rows = [copy.deepcopy(row)] if tag == 'ms' else []
                return dict(loggedIn=True, ready=True, tag=tag, rows=rows,
                            empty=not rows, page=1 if rows else 0, pages=1 if rows else 0)
        source = ReplySource()
        # Establish the actual empty-filter baseline before a synthetic change.
        from job_agent.platforms.job51 import status
        from job_agent.monitor.delta import ConversationCursor
        cursor = ConversationCursor(self.store, '51job', 48)
        all_rows = [r for p in observed for r in p['rows']]
        for summary in status.conversation_summaries({'': all_rows, 'cy': [], 'xq': [], 'ms': []}):
            cursor.select(summary)
        with self.store.transaction():
            cursor.commit(self.store)
        self.close_loop(source, lambda: Page('51job'), row['id'], status_only=True)

    def test_nowcoder_synthetic_contract_invitation_not_live_message_evidence(self):
        from job_agent.platforms.nowcoder.replies import ReplySource
        row = {'id': 1, 'jobId': 2, 'hrId': 3, 'jobName': '示例岗位',
               'latestMsg': {'id': 4, 'createTime': (NOW-1)*1000}, 'unreadCount': 1}
        roster = {'status': 200, 'code': 0, 'data': {'datas': [row], 'totalCount': 1, 'totalPage': 1}}
        data = {'status': 200, 'code': 0, 'owner_id': 5, 'conversation_id': '1',
                'data': {'messageList': [{'id': 4, 'sender': 3, 'createTime': (NOW-1)*1000, 'content': INVITATION}]}}
        def page():
            return FakePage('nowcoder', {'nowcoder.guard': {'logged_in': True},
                'nowcoder.roster': copy.deepcopy(roster), 'nowcoder.messages': copy.deepcopy(data)})
        self.close_loop(ReplySource(), page, '2')


class EffectUnknownFourPlatformClosureTests(FourPlatformClosureTests):
    """A persisted effect marker followed by an unknown receipt remains monitored."""
    history = [('unverified', 'interrupted'), ('unverified', 'receipt_unknown')]


class ApplicationGreetingUnknownFourPlatformClosureTests(FourPlatformClosureTests):
    """Positive application receipt with an unknown greeting uses the same chain."""
    history = [('unverified', 'application_confirmed_greeting_unknown')]


class ApplicationAttachmentUnknownFourPlatformClosureTests(FourPlatformClosureTests):
    """Positive application receipt with an unknown attachment uses the same chain."""
    history = [('unverified', 'application_confirmed_attachment_unknown')]
