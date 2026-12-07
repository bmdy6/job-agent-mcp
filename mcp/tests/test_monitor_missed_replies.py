"""Synthetic offline regressions for missed replies; no account or website access."""
import os
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from job_agent.browser.base import FakePage, FakeSpace, RiskControl
from job_agent.config import Settings
from job_agent.monitor.delta import ConversationCursor
from job_agent.monitor.notifications import poll_replies
from job_agent.monitor.repository import ingest
from job_agent.platforms.base import ConversationSummary, ReplyEvent
from job_agent.platforms.boss import pages as boss
from job_agent.platforms.zhilian import pages as zhilian
from job_agent.platforms.maimai import messages as maimai
from job_agent.platforms.nowcoder import messages as nowcoder
from job_agent.platforms.nowcoder.replies import ReplySource
from job_agent.store import SQLiteDeliveryStore
from tests.test_nowcoder_monitor import ROW, MSG, PAYLOAD
from tests.test_maimai_replies import ROW as MM_ROW, MESSAGE, DIALOGUE


def event(platform='boss', job='job', message='chat:1', direction='incoming'):
    return ReplyEvent(platform, message, job, 'Synthetic company', 'Engineer', direction,
                      '[简历请求]', time.time(), 'https://example.invalid/chat', {'recruitment': True})


class ParserTests(unittest.TestCase):
    def test_nowcoder_common_and_unknown_bodies(self):
        for content, expected in [({'interviewInviteMsg': {}}, '[面试卡片]'),
                                  ({'resumeRequestMsg': {}}, '[简历请求]'),
                                  ({'jobCardMsg': {}}, '[职位卡片]'),
                                  ({'futureMsg': {'private': 'never emit'}}, '[未知消息类型:futureMsg]')]:
            with self.subTest(content=content):
                self.assertEqual(nowcoder._extract_body(content), expected)
        self.assertEqual(nowcoder._extract_body({'richTextMsg': {'content': '<p>hello<br>world</p>'}}), 'hello\nworld')
        self.assertIsNone(nowcoder._extract_body({'systemMsg': {'text': 'advert'}}))

    def test_nowcoder_failed_conversation_does_not_ack_or_block_good_commit(self):
        second = {**ROW, 'id': 2}
        bad = {**MSG, 'data': {'messageList': [{**MSG['data']['messageList'][0], 'sender': 999,
                                                'content': {'textMsg': {'text': 'PRIVATE'}}}]}}
        page = FakePage('synthetic')
        page.evaluate = Mock(side_effect=[{'logged_in': True},
            {**PAYLOAD, 'data': {**PAYLOAD['data'], 'datas': [ROW, second], 'totalCount': 2}},
            bad, {**MSG, 'conversation_id': '2'}])
        with tempfile.TemporaryDirectory() as home, SQLiteDeliveryStore(Path(home)/'db') as store:
            store.save_monitor_conversations('nowcoder', 0, [])
            cursor = ConversationCursor(store, 'nowcoder', 24)
            with self.assertLogs('job_agent.platforms.nowcoder.replies', level='WARNING') as logs:
                events = ReplySource().fetch(FakeSpace('synthetic', pages=[page]), cursor=cursor)
            self.assertNotIn('PRIVATE', str(logs.output))
            self.assertNotIn('999', str(logs.output))
            self.assertIn('reason_code=conversation_parse_failed', str(logs.output))
            self.assertEqual(ingest(store, 'nowcoder', events, cursor=cursor), 1)
            self.assertEqual(set(store.monitor_conversations('nowcoder')), {'2'})
            self.assertEqual([r['message_id'] for r in store.list_replies()], ['2:4'])
            self.assertTrue(page.closed)

    def test_nowcoder_risk_is_not_swallowed(self):
        page = FakePage('synthetic')
        page.evaluate = Mock(side_effect=[{'logged_in': True}, PAYLOAD, {'status': 200, 'code': 1125}])
        cursor = Mock(); cursor.select.return_value = True
        with self.assertRaises(RiskControl):
            ReplySource().fetch(FakeSpace('synthetic', pages=[page]), cursor=cursor)
        cursor.acknowledge.assert_not_called()

    def test_maimai_different_ids_keep_identical_text(self):
        items = [MESSAGE, {**MESSAGE, 'id': 10, 'crtimestamp': 1001}]
        self.assertEqual([e.message_id for e in maimai.events({**DIALOGUE, 'dialogues': items}, MM_ROW)],
                         ['42:9', '42:10'])

    def test_maimai_stable_id_and_fallback_fingerprint(self):
        no_id={**MESSAGE, 'id': None, 'crtimestamp': 998}
        items=[MESSAGE, MESSAGE, no_id, no_id, {**no_id, 'crtimestamp': 999}]
        first=maimai.events({**DIALOGUE, 'dialogues': items}, MM_ROW)
        self.assertEqual(len(first), 3)
        self.assertEqual(first, maimai.events({**DIALOGUE, 'dialogues': list(reversed(items))}, MM_ROW))
        self.assertTrue(first[0].message_id.startswith('42:fingerprint:'))
        self.assertTrue(first[0].extra['recruitment'])
        social={**MM_ROW, 'u2': {**MM_ROW['u2'], 'position': 'Engineer'}}
        self.assertFalse(maimai.events(DIALOGUE, social)[0].extra['recruitment'])

    def test_nowcoder_bad_summary_does_not_block_another_conversation(self):
        page=FakePage('synthetic')
        page.evaluate=Mock(side_effect=[{'logged_in': True}, {**PAYLOAD, 'data': {
            **PAYLOAD['data'], 'datas': [{**ROW, 'hrId': 'not logged', 'jobId': None}, ROW], 'totalCount': 2}}, MSG])
        cursor=Mock();cursor.select.return_value=True
        with self.assertLogs('job_agent.platforms.nowcoder.replies', level='WARNING') as logs:
            events=ReplySource().fetch(FakeSpace('synthetic', pages=[page]), cursor=cursor)
        self.assertEqual(len(events), 1)
        cursor.acknowledge.assert_called_once_with(nowcoder.summary(ROW))
        self.assertNotIn('not logged', str(logs.output))

    def test_boss_hr_cards_and_advert_are_distinct(self):
        for kind, body in [('resumeRequest', '[简历请求]'), ('interview', '[面试卡片]'), ('image', '[图片]')]:
            row = dict(id='1', job_id='job', conversation_id='chat', direction='incoming',
                       time=time.time(), card=True, body='', message_type=kind)
            e = boss.events({'rows': [row]})[0]
            self.assertEqual((e.direction, e.body), ('incoming', body))
            self.assertTrue(e.extra['recruitment'])
            self.assertEqual(boss.events({'rows': [{**row, 'direction': 'system'}]})[0].direction, 'system')
            self.assertEqual(boss.events({'rows': [{**row, 'message_type': 'advert'}]})[0].direction, 'system')
            self.assertEqual(boss.events({'rows': [{**row, 'message_type': 'advert', 'card': False, 'body': 'advert'}]})[0].direction, 'system')

    def test_zhilian_nontext_direction_and_advert(self):
        for kind, body in [('resumeRequest', '[简历请求]'), ('interview', '[面试卡片]'), ('image', '[图片]')]:
            row = {'msg': dict(idServer='1', fromMe=False, flow='in', time=time.time(), type=kind),
                   'session': dict(sessionId='chat', jobNumber='job')}
            e = zhilian.events({'messages': [row]})[0]
            self.assertEqual((e.direction, e.body), ('incoming', body))
            self.assertTrue(e.extra['recruitment'])
            row['msg'].update(type='custom', cardType='336', content={'title': 'advert'})
            self.assertEqual(zhilian.events({'messages': [row]})[0].direction, 'system')
            row['msg'].update(type='text', system=True, body='advert')
            self.assertEqual(zhilian.events({'messages': [row]})[0].direction, 'system')

    @unittest.skipUnless(shutil.which('node'), 'Node required for offline JS projection')
    def test_zhilian_projection_keeps_interaction_type_without_private_payload(self):
        harness="""
const msg={idServer:'1',fromMe:false,flow:'in',time:1800000000,type:'custom',cardType:'requestResume',
content:{resumeRequest:{private:'PRIVATE'}}};
const session={sessionId:'chat',jobNumber:'job'};
global.document={querySelectorAll:()=>[{__vue__:{$props:{msg,session}}}]};
const project=eval('('+process.argv[1]+')');
console.log(JSON.stringify(project()));
"""
        result=subprocess.check_output(['node','-e',harness,zhilian.MESSAGES_JS], text=True)
        self.assertNotIn('PRIVATE', result)
        e=zhilian.events(json.loads(result))[0]
        self.assertEqual((e.direction,e.body),('incoming','[简历请求]'))


class InboundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=self.tmp.name, JOB_AGENT_TG_BOT_TOKEN='synthetic-token'); env.start(); self.addCleanup(env.stop)
        self.store = SQLiteDeliveryStore(Path(self.tmp.name)/'db'); self.addCleanup(self.store.close)

    def test_unmatched_and_existing_unsent_notify_without_delivery_or_reapplication(self):
        existing = self.store.upsert_job(platform='boss', platform_job_id='job',
                                        url='https://example.invalid/job', title='Engineer')
        cfg = Settings.model_validate({'engine': {
            'platforms': {p: {'enabled': True, 'greeting_max_length': 100, 'greeting': 'hello'} for p in ('boss','maimai')},
            'monitor': {'classification_enabled': False, 'platforms': ['boss', 'maimai']}},
            'notify': {'enabled': True, 'channels': {'test': {'type': 'telegram', 'enabled': True, 'chat_id': 'fixture'}}}})
        self.assertEqual([j['id'] for j in self.store.daily_candidates(cfg.engine, cutoff=999)], [existing])
        for e in (event(), event('maimai', 'maimai-chat:42')):
            self.assertEqual(ingest(self.store, e.platform, [e]), 1)
            self.assertEqual(ingest(self.store, e.platform, [e]), 0)
        self.assertEqual(self.store.schema_version, 7)
        self.assertEqual(len(self.store.list_jobs()), 2)
        self.assertEqual(self.store.list_replies()[0]['job_id'], existing)
        self.assertEqual(len(self.store.list_monitor_jobs()), 2)
        self.assertEqual(self.store.list_deliveries(), [])

        self.assertEqual(self.store.connection.execute('SELECT COUNT(*) FROM delivery_queue').fetchone()[0], 0)
        # Even later collection of a real URL must not turn inbound chat into a new application.
        self.store.upsert_job(platform='maimai', platform_job_id='maimai-chat:42', url='https://example.invalid/job')
        self.assertEqual(self.store.daily_candidates(cfg.engine, cutoff=999), [])
        with patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            self.assertEqual(poll_replies(self.store, cfg)['sent'], 2)
            self.assertEqual(poll_replies(self.store, cfg)['sent'], 0)
            self.assertEqual(send.call_count, 2)
        self.assertEqual(self.store.list_deliveries(), [])

    def test_restart_and_changed_job_mapping_do_not_duplicate_records(self):
        e=event('maimai', 'maimai-chat:42')
        self.assertEqual(ingest(self.store, 'maimai', [e]),1)
        with SQLiteDeliveryStore(self.store.path) as reopened:
            self.assertEqual(ingest(reopened, 'maimai', [e]),0)
            self.assertEqual(ingest(reopened, 'maimai', [replace(e,platform_job_id='other')]),0)
            self.assertEqual(len(reopened.list_jobs()),1)
            self.assertEqual(len(reopened.list_replies()),1)
            self.assertEqual(len(reopened.list_monitor_jobs()),1)


    def test_card_events_notify_from_real_parsers(self):
        stamp=time.time()
        boss_event=boss.events({'rows': [dict(id='1', job_id='job', direction='incoming', time=stamp,
                                               card=True, message_type='image')]})[0]
        zl_event=zhilian.events({'messages': [{'msg': dict(idServer='1',fromMe=False,flow='in',time=stamp,type='interview'),
                                               'session': dict(sessionId='chat',jobNumber='job')} ]})[0]
        cfg=Settings.model_validate({'notify': {'enabled': True, 'channels': {
            'fixture': {'type': 'telegram', 'enabled': True, 'chat_id': 'fixture'}}}})
        for e in (boss_event,zl_event):
            self.assertEqual(ingest(self.store,e.platform,[e]),1)
        with patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            self.assertEqual(poll_replies(self.store,cfg)['sent'],2)
            self.assertIn('[图片]',str(send.call_args_list))
            self.assertIn('[面试卡片]',str(send.call_args_list))

    def test_unconfirmed_system_and_outgoing_cannot_create_jobs(self):
        for e in (replace(event(), extra={}), event(direction='system'), event(direction='outgoing')):
            self.assertEqual(ingest(self.store, 'boss', [e]), 0)
        self.assertEqual(self.store.list_jobs(), [])

    def test_ingest_failure_rolls_back_jobs_replies_and_cursor(self):
        cursor = ConversationCursor(self.store, 'boss', 24)
        cursor.acknowledge(ConversationSummary('chat', '1', 1))
        with patch.object(self.store, 'add_reply', side_effect=RuntimeError('synthetic')):
            with self.assertRaises(RuntimeError): ingest(self.store, 'boss', [event()], cursor=cursor)
        self.assertEqual(self.store.list_jobs(), [])
        self.assertEqual(self.store.monitor_conversations('boss'), {})
