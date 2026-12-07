"""Synthetic end-to-end reply lifecycle, no network or production files."""
import os
import tempfile
import time
import unittest
from unittest.mock import patch
from job_agent.config import Settings, SalutationSettings
from job_agent.platforms.salutation import prefix
from job_agent.platforms.boss import pages
from job_agent.platforms.boss.replies import ReplySource
from job_agent.browser.base import FakeBrowser, FakeSpace
from job_agent.monitor import Monitor
from job_agent.store import Store
from job_agent.ops.replies import pending
import test_boss_monitor as boss_tests


class ReplyLoop(unittest.TestCase):
    def test_cycle(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home, JOB_AGENT_TG_BOT_TOKEN='offline-fixture'), patch('job_agent.config.monitor.in_hours', return_value=True), patch('job_agent.notify.send_one', return_value={'success':True}) as send:
            with Store() as store:
                jid=store.upsert_job(platform='boss',platform_job_id='job',company='Synthetic',title='Role')
                store.record_delivery(jid,status='sent')
                cfg=Settings.model_validate({'notify':{'enabled':True,'channels':{'tg':{'enabled':True,'type':'telegram','chat_id':'fake'}}}})
                space=FakeSpace(cfg.engine.monitor.task_space_name)
                monitor=Monitor(FakeBrowser({space.name:space}),[ReplySource()],store,cfg)
                now=time.time()-10
                # First inbound, resume receipt, another HR question, another user reply.
                for i,(direction,body,system,expected,notifications) in enumerate([
                    ('incoming','方便发一份简历吗？','',1,1),
                    ('system','','您的附件简历 测试.pdf 已发送给Boss点击查看附件',0,1),
                    ('incoming','什么时候可以到岗？','',1,2),
                    ('outgoing','下周可以到岗','',0,2),
                ]):
                    row=dict(encryptJobId='job',uniqueId='session',lastMsgId=str(i+1),unreadCount=1,lastTS=(now+i)*1000)
                    data=dict(current_job_id='job',current_conversation_id='session',rows=[dict(id=str(i+1),job_id='job',conversation_id='session',direction=direction,body=body,system_text=system,time=now+i)])
                    page=boss_tests.MonitorSourceTests().page([row],data)
                    space._pages.append(page)
                    self.assertEqual(monitor.poll_once()['failed'],0)
                    self.assertEqual(len(pending(store,cfg,include_draft=False)),expected)
                    self.assertEqual(send.call_count,notifications)
                    if send.called:self.assertEqual(send.call_args.kwargs['topic'],'reply')
                    self.assertFalse(any(a[0] in {'fill','press'} for a in page.actions))
                    space._pages.append(boss_tests.MonitorSourceTests().page([row],data))
                    self.assertEqual(monitor.poll_once()['added'],0)
                    self.assertEqual(send.call_count,notifications)
                    self.assertEqual(len(pending(store,cfg,include_draft=False)),expected)

    def test_nontext(self):
        for kind in ('resume','sticker','image','file','dialog','unknown'):
            row=dict(id='1',job_id='job',conversation_id='c',direction='outgoing',body='',card=True,message_type=kind,time=time.time())
            event=pages.events({'rows':[row]})[0]
            self.assertEqual(event.direction,'outgoing');self.assertTrue(event.body.startswith('[已发送'))
        for text in ('附件简历请求已发送','对方已查看了您的附件简历','附件简历预览'):
            row=dict(id='1',job_id='job',direction='system',system_text=text,time=time.time())
            self.assertEqual(pages.events({'rows':[row]})[0].direction,'system')

    def test_salutation(self):
        cfg=SalutationSettings()
        self.assertEqual(prefix('介绍自己','张女士 · 招聘经理',cfg),'张经理您好，介绍自己')
        self.assertEqual(prefix('介绍自己','林先生',cfg),'林经理您好，介绍自己')
        self.assertEqual(prefix('介绍自己','未知信息',cfg),'您好，介绍自己')
        self.assertEqual(prefix('介绍自己','',SalutationSettings(enabled=False)),'介绍自己')
        self.assertEqual(prefix('介绍自己','张女士 · 招聘经理',SalutationSettings(title_priority=['女士','经理'])),'张经理您好，介绍自己')

    def test_full_virtual_list_includes_old_and_pinned(self):
        result=boss_tests.ProjectionTests().run_js('''const fullList=Array.from({length:101},(_,i)=>({uniqueId:'s'+i,encryptJobId:'j'+i,lastMsgId:i,unreadCount:0}));
global.document={querySelectorAll:()=>[{__vue__:{$parent:{$parent:{fullList}}}}]};''',pages.LIST_JS)
        self.assertEqual(len(result['rows']),101)

    def test_delivery_applies_ephemeral_salutation(self):
        from test_adapters_boss_zhilian import Adapters
        helper=Adapters()
        adapter,page=helper.make(helper.cases[0])
        adapter.salutation=SalutationSettings()
        page.responses['boss.salutation']='张女士 · 招聘经理'
        page.responses['#chat-input']='张经理您好，全文'
        adapter.send_greeting('全文')
        self.assertIn(('fill',pages.INPUT,'张经理您好，全文'),page.actions)
        self.assertEqual(adapter.greeting,'张经理您好，全文')

    def test_timestamp_change_selects_old_session(self):
        from job_agent.monitor.delta import ConversationCursor
        from job_agent.platforms.base import ConversationSummary
        from unittest.mock import Mock
        store=Mock()
        store.monitor_baseline.return_value=1
        store.monitor_conversations.return_value={'old':{'last_message_id':'same','last_time':100}}
        store.monitor_missing_conversations.return_value={}
        cursor=ConversationCursor(store,'boss',48)
        self.assertTrue(cursor.select(ConversationSummary('old','same',0,101)))
        self.assertFalse(cursor.select(ConversationSummary('old','same',0,100)))

    def test_backfill_outbound_only_and_idempotent(self):
        from job_agent.monitor.backfill_outbound import repair
        from job_agent.platforms.base import ReplyEvent
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,JOB_AGENT_HOME=home):
            with Store() as store:
                jid=store.upsert_job(platform='boss',platform_job_id='job')
                store.record_delivery(jid,status='sent')
                events=[ReplyEvent('boss','c:1','job','','','incoming','HR question',time.time(),''),
                        ReplyEvent('boss','c:2','job','','','outgoing','Private reply',time.time(),'')]
                self.assertEqual(repair(store,events),1)
                self.assertEqual(repair(store,events),0)
                self.assertEqual(store.list_replies()[0]['body'],'[已发送文字回复]')
