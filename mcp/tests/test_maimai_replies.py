import copy
import shutil
import subprocess
import unittest
from unittest.mock import Mock

from job_agent.browser.base import FakePage, FakeSpace, PageTimeout, RiskControl
from job_agent.platforms.maimai import messages, pages
from job_agent.platforms.maimai.replies import ReplySource
from job_agent.monitor.delta import ConversationCursor

ROW={'id':42,'badge':1,'status_timestamp':1000,'latest_dialog':{'id':9},
     'u2':{'name':'招聘者','company':'公司','position':'HR'}}
ROSTER={'status':200,'result':'ok','messages':[ROW],'count':1,'hasmore':0}
MESSAGE={'id':9,'mid':42,'type':123,'is_me':0,'crtimestamp':1000,'text':'职位沟通'}
DIALOGUE={'status':200,'result':'ok','dialogues':[MESSAGE]}
CARD={'center':{'title':'工程师','sub_title':'20-30K','link_object':{'title':'招聘公司'}}}


def fake_page(roster=None,dialogue=None,state=None):
    return FakePage('p1',{'maimai.chat_ready':state or {'url':'https://maimai.cn/chat','observed':True},
                         'maimai.roster':ROSTER if roster is None else roster,
                         'maimai.messages':DIALOGUE if dialogue is None else dialogue})


class MaimaiReplyTests(unittest.TestCase):
    def fetch(self,page,cursor=None,**kwargs):
        return ReplySource().fetch(FakeSpace('t',pages=[page]),cursor=cursor,**kwargs)

    def test_cursor_required_and_no_effects(self):
        p=fake_page()
        with self.assertRaises(pages.Unverified):self.fetch(p)
        self.assertTrue(p.closed)
        self.assertFalse(any('maimai.messages' in str(a) for a in p.actions))

    def test_selected_ack_after_read_only_parse(self):
        p=fake_page();cursor=Mock();cursor.select.return_value=True
        events=self.fetch(p,cursor)
        self.assertEqual(len(events),1)
        e=events[0]
        self.assertEqual((e.platform,e.message_id,e.platform_job_id,e.direction,e.company,e.job_title,e.body,e.occurred_at,e.chat_url),
                         ('maimai','42:9','maimai-chat:42','incoming','公司','招聘者 · HR','职位沟通',1000.,'https://maimai.cn/chat'))
        cursor.acknowledge.assert_called_once_with(messages.summary(ROW))
        self.assertTrue(p.closed)
        self.assertTrue(all(a[0] in ('goto','evaluate') for a in p.actions))

    def test_baseline_and_unchanged_skip_dialogue(self):
        for baseline,previous in [(None,{}),(0,{'42':{'last_message_id':'9'}})]:
            store=Mock();store.monitor_baseline.return_value=baseline;store.monitor_conversations.return_value=previous
            store.monitor_missing_conversations.return_value={}
            cursor=ConversationCursor(store,'maimai',24)
            p=fake_page(roster={**ROSTER,'messages':[{**ROW,'badge':0}]})
            self.assertEqual(self.fetch(p,cursor),[])
            self.assertFalse(any('maimai.messages' in str(a) for a in p.actions))
            self.assertIn('42',cursor.pending)

    def test_conversation_url_uses_contact_id(self):
        for uid in (12345, '12345'):
            row={**ROW,'raw_mid':67890,'u2':{**ROW['u2'],'id':uid}}
            self.assertEqual(messages.events(DIALOGUE,row)[0].chat_url,
                             'https://maimai.cn/chat?target=12345')

    def test_conversation_url_falls_back_for_missing_or_invalid_contact_id(self):
        for uid in (None, True, False, '', -1, '-1', 'abc', 0, '0', 1.5, ' 12345'):
            row={**ROW,'u2':{**ROW['u2'],'id':uid}}
            with self.subTest(uid=uid):
                self.assertEqual(messages.events(DIALOGUE,row)[0].chat_url,'https://maimai.cn/chat')
        self.assertEqual(messages.events(DIALOGUE,ROW)[0].chat_url,'https://maimai.cn/chat')

    def test_unread_baseline_and_changed_select(self):
        for baseline,previous in [(None,{}),(0,{'42':{'last_message_id':'8'}})]:
            store=Mock();store.monitor_baseline.return_value=baseline;store.monitor_conversations.return_value=previous
            store.monitor_missing_conversations.return_value={}
            cursor=ConversationCursor(store,'maimai',24)
            self.assertEqual(len(self.fetch(fake_page(),cursor)),1)
            self.assertIn('42',cursor.pending)

    def test_empty_roster(self):
        self.assertEqual(self.fetch(fake_page(roster={**ROSTER,'messages':[],'count':0})),[])

    def test_official_filters(self):
        variants=[{'id':1},{'deleted':True},{'u2':None}]
        variants += [{'u2':{**ROW['u2'],key:value}} for key,values in
                     [('company',['脉脉','企业号']),('position',['官方账号','运营']),
                      ('name',['脉脉官方服务','脉脉','活动运营官','人脉小助手','求职小助手'])] for value in values]
        for patch in variants:
            with self.subTest(patch=patch):
                self.assertIsNone(messages.summary({**ROW,**patch}))
                self.assertEqual(self.fetch(fake_page(roster={**ROSTER,'messages':[{**ROW,**patch}]})),[])

    def test_summary_defaults_and_fallback(self):
        row=copy.deepcopy(ROW);row.pop('badge');row.pop('status_timestamp');row['latest_dialog_timestamp']=1001
        s=messages.summary(row)
        self.assertEqual((s.conversation_id,s.last_message_id,s.unread_count,s.last_time),('42','9',0,1001.))

    def test_invalid_summary(self):
        for patch in [{'id':None},{'badge':-1},{'badge':True},{'latest_dialog':{}},
                      {'status_timestamp':float('nan')},{'status_timestamp':True}]:
            with self.subTest(patch=patch),self.assertRaises(pages.Unverified):messages.summary({**ROW,**patch})

    def test_guard_errors_close_before_roster(self):
        for state,error in [({'risk':True,'login':True},RiskControl),({'login':True},pages.LoginRequired),
                            ({'ready':False},PageTimeout),({'ready':True},pages.Unverified),
                            ({'url':'https://evil.example','observed':True},pages.Unverified)]:
            p=fake_page(state=state)
            with self.subTest(state=state),self.assertRaises(error):self.fetch(p)
            self.assertTrue(p.closed)
            self.assertFalse(any('maimai.roster' in str(a) for a in p.actions))
        self.assertEqual(pages.LoginRequired.code,'login_required')

    def test_bad_dialogue_never_acknowledges(self):
        bad=[{**DIALOGUE,'dialogues':[]},{**DIALOGUE,'result':'error'}]
        for patch in [{'mid':43},{'is_me':None},{'is_me':2},{'id':None},{'text':None},
                      {'crtimestamp':float('inf')},{'crtimestamp':0},{'type':None}]:
            bad.append({**DIALOGUE,'dialogues':[{**MESSAGE,**patch}]})
        for data in bad:
            p=fake_page(dialogue=data);cursor=Mock();cursor.select.return_value=True
            with self.subTest(data=data),self.assertRaises(pages.Unverified):self.fetch(p,cursor)
            cursor.acknowledge.assert_not_called();self.assertTrue(p.closed)

    def test_invalid_roster_fails_before_selection(self):
        for patch in [{'messages':None},{'messages':[ROW,ROW]},{'count':-1},
                      {'hasmore':None},{'status':500},{'result':'error'}]:
            p=fake_page(roster={**ROSTER,**patch});cursor=Mock()
            with self.subTest(patch=patch),self.assertRaises(pages.Unverified):self.fetch(p,cursor)
            cursor.select.assert_not_called()

    def test_job_card_context_and_redundant_card(self):
        card={**MESSAGE,'id':8,'type':124,'text':'[消息卡片]','common_card':CARD,'crtimestamp':999}
        e=messages.events({**DIALOGUE,'dialogues':[card,MESSAGE]},ROW)[0]
        self.assertEqual((e.company,e.job_title,e.body),('招聘公司','工程师（20-30K）','职位沟通'))
        only=messages.events({**DIALOGUE,'dialogues':[{**card,'id':9}]},ROW)
        self.assertEqual(only[0].body,'[职位邀请] 工程师 20-30K · 招聘公司')
        no_salary=copy.deepcopy(card);no_salary['common_card']['center'].pop('sub_title')
        self.assertEqual(messages.events({**DIALOGUE,'dialogues':[no_salary,MESSAGE]},ROW)[0].job_title,'工程师')

    def test_distinct_ids_repeated_text_and_direction_since(self):
        items=[{**MESSAGE,'id':11,'type':118,'crtimestamp':1002},
               {**MESSAGE,'id':10,'type':118,'crtimestamp':1001},MESSAGE,
               {**MESSAGE,'id':12,'is_me':True,'crtimestamp':1003}]
        events=messages.events({**DIALOGUE,'dialogues':items},ROW)
        self.assertEqual([(e.message_id,e.direction) for e in events],[('42:9','incoming'),('42:10','incoming'),('42:11','incoming'),('42:12','outgoing')])
        self.assertEqual(len(messages.events({**DIALOGUE,'dialogues':items},ROW,since=1000)),3)
        self.assertEqual(messages.events(DIALOGUE,ROW,since=1000),[])

    def test_javascript_contract(self):
        self.assertIn('i<32',messages.READY_JS);self.assertIn('250',messages.READY_JS)
        self.assertIn("getEntriesByType('resource')",messages.READY_JS)
        for script in (messages.READY_JS,messages.roster_js(),messages.messages_js('42')):
            self.assertNotIn('.click(',script);self.assertNotIn("method:'POST'",script)
        self.assertIn("credentials:'include'",messages.roster_js())
        script=messages.messages_js('42')
        self.assertIn('/groundhog/msg/v5/get_dlg',script)
        for key in ('_csrf','_csrf_token','before_did','count','push_permit'):self.assertIn(key,script)
        for mid in ("42';alert(1)",None,True,-1):
            with self.assertRaises(ValueError):messages.messages_js(mid)

    def test_paginated_roster_before_any_dialogue(self):
        p=fake_page();cursor=Mock();cursor.select.return_value=True
        second={**ROW,'id':43,'latest_dialog':{'id':10}}
        responses=[{'observed':True},{**ROSTER,'hasmore':1},
                   {**ROSTER,'messages':[second]},DIALOGUE,
                   {**DIALOGUE,'dialogues':[{**MESSAGE,'id':10,'mid':43}]}]
        p.evaluate=Mock(side_effect=responses)
        self.assertEqual(len(self.fetch(p,cursor)),2)
        scripts=[call.args[0] for call in p.evaluate.call_args_list]
        self.assertIn('maimai.roster',scripts[1]);self.assertIn('maimai.roster',scripts[2])
        self.assertIn("set('page','1')",scripts[2])
        self.assertEqual(cursor.acknowledge.call_count,2)

    def test_older_page_job_card_supplies_context_without_extra_card_event(self):
        row={**ROW,'latest_dialog':{'id':20},'u2':{**ROW['u2'],'position':'Engineer'}}
        newest=[{**MESSAGE,'id':i,'crtimestamp':1000+i} for i in range(20,10,-1)]
        older=[{**MESSAGE,'id':10,'type':124,'common_card':CARD},MESSAGE]
        page=fake_page();cursor=Mock();cursor.select.return_value=True
        page.evaluate=Mock(side_effect=[{'observed':True},{**ROSTER,'messages':[row]},
            {**DIALOGUE,'dialogues':newest},{**DIALOGUE,'dialogues':older}])
        events=self.fetch(page,cursor,since=0)
        self.assertEqual(len(events),11)
        self.assertTrue(all(e.extra['recruitment'] and e.company=='招聘公司' for e in events))
        self.assertFalse(any(e.body.startswith('[职位邀请]') for e in events))
        cursor.acknowledge.assert_called_once()

    def test_incomplete_and_unbounded_pagination_fail_closed(self):
        for payload in ({**ROSTER,'messages':[],'hasmore':1}, {**ROSTER,'hasmore':1}):
            cursor=Mock();p=fake_page(roster=payload)
            with self.assertRaises(pages.Unverified):self.fetch(p,cursor)
            cursor.select.assert_not_called();self.assertTrue(p.closed)

    def test_auth_failure(self):
        for status in (401,403):
            with self.assertRaises(pages.LoginRequired):messages.roster({**ROSTER,'status':status})

    @unittest.skipUnless(shutil.which('node'),'Node required for page JavaScript execution')
    def test_page_javascript_wait_and_get_contract(self):
        harness = r"""
const run=async()=>{
 let waits=0,calls=[];
 global.location={href:'https://maimai.cn/chat',origin:'https://maimai.cn',pathname:'/chat'};
 global.document={readyState:'complete',body:{innerText:'x'.repeat(40)},querySelectorAll:()=>[]};
 let entries=[];
 global.performance={getEntriesByType:()=>entries};
 global.setTimeout=resolve=>{waits++;resolve();};
 global.fetch=async(url,options)=>{calls.push({url:String(url),options});return {status:200,json:async()=>({result:'ok'})};};
 const waiting=await READY();
 if(waits!==32||waiting.observed||!waiting.ready)throw Error('wait bound');
 entries=[{name:'https://maimai.cn/sdk/chat/msg/v5/get_msg_by_ldtime?u=7&channel=web_im&version=1&_csrf=test&_csrf_token=test2&ver_code=web_1&push_permit=1&appid=1&count=100&page=0&only_unread=0'}];
 if(!(await READY()).observed)throw Error('roster not detected');
 await ROSTER();await DIALOGUE();
 const roster=new URL(calls[0].url),dlg=new URL(calls[1].url);
 if(roster.searchParams.get('page')!=='2'||roster.searchParams.get('only_unread')!=='0')throw Error('roster params');
 if(dlg.pathname!=='/groundhog/msg/v5/get_dlg'||dlg.searchParams.get('mid')!=='42'||dlg.searchParams.get('count')!=='10'||dlg.searchParams.get('before_did')!=='0')throw Error('dialogue params');
 for(const key of ['u','channel','version','_csrf','_csrf_token','ver_code','push_permit','appid'])
 if(dlg.searchParams.get(key)!==roster.searchParams.get(key))throw Error('auth params');
 if(calls.some(c=>c.options.method!=='GET'||c.options.credentials!=='include'))throw Error('read only');
 location.pathname='/login';if(!(await READY()).login)throw Error('login');
 document.querySelectorAll=()=>[{getClientRects:()=>[1],innerText:'安全验证',matches:()=>true}];
 if(!(await READY()).risk)throw Error('risk');
};run().catch(e=>{console.error(e);process.exitCode=1;});
"""
        for name,script in [('READY',messages.READY_JS),('ROSTER',messages.roster_js(2)),('DIALOGUE',messages.messages_js(42))]:
            harness=harness.replace(name+'()', '('+script+')()')
        result=subprocess.run(['node','-e',harness],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_monitor_registration_and_opt_in(self):
        from job_agent.config import Settings
        from job_agent.monitor.runtime import create_sources
        cfg=Settings.model_validate({'engine':{'monitor':{'platforms':['maimai']}}})
        self.assertTrue(cfg.engine.monitor.enabled('maimai'))
        self.assertEqual([s.platform for s in create_sources(None,cfg.engine.monitor)],['maimai'])
        self.assertNotIn('maimai',Settings().engine.monitor.platforms)
