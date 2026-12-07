import unittest
from job_agent.platforms.zhilian import default_greeting as site


class AsyncSettingsPage:
    def __init__(self, outcome='accepted'):
        self.rows=[{'id':1,'text':'旧文案','selected':True}]
        self.outcome=outcome;self.pending=None;self.text='';self.clicks=[];self.navigations=0
    def evaluate(self, js):
        if 'zhilian.wait_update' in js:
            if self.outcome!='accepted':return {'state':self.outcome,**({'reason':'sensitive_content'} if self.outcome=='rejected' else {})}
            if self.pending=='save':self.rows.append({'id':2,'text':self.text,'selected':False})
            elif self.pending=='default':
                for row in self.rows:row['selected']=row['text']==self.text
            self.pending=None
            return {'state':'accepted'}
        if 'zhilian.default_greeting' in js:return {'ready':True,'origin':'https://i.zhaopin.com','path':'/im/greeting/setting','rows':self.rows}
        return self.text
    def click(self, selector):
        self.clicks.append(selector)
        if selector==site.SAVE:self.pending='save'
        elif selector.endswith('.greeting-list__default'):self.pending='default'
    def fill(self, selector, text, **kwargs):self.text=text
    def goto(self, *args, **kwargs):
        if self.pending:raise AssertionError('Navigation would cancel an unacknowledged write')
        self.navigations+=1
    def wait_for(self, *args, **kwargs):pass


class GreetingSyncAckTests(unittest.TestCase):
    def test_save_and_default_each_wait_for_positive_ack_before_reloading(self):
        page=AsyncSettingsPage()
        self.assertTrue(site.synchronize(page,'新文案',True)['verified'])
        self.assertEqual(page.navigations,2)
        self.assertEqual(page.clicks.count(site.SAVE),1)

    def test_site_rejection_is_specific_and_never_replays_or_navigates(self):
        page=AsyncSettingsPage('rejected')
        with self.assertRaisesRegex(ValueError,'敏感词'):
            site.synchronize(page,'新文案',True)
        self.assertEqual(page.clicks.count(site.SAVE),1)
        self.assertEqual(page.navigations,0)
        self.assertTrue(page.rows[0]['selected'])

    def test_unknown_save_result_keeps_the_original_default_and_does_not_retry(self):
        page=AsyncSettingsPage('timeout')
        with self.assertRaisesRegex(ValueError,'未确认'):
            site.synchronize(page,'新文案',True)
        self.assertEqual(page.clicks.count(site.SAVE),1)
        self.assertEqual(page.navigations,0)


class WaitProjectionTests(unittest.TestCase):
    def run_projection(self, rejected=False, whitespace=False):
        import json, subprocess
        text='新文案 READ SELECTED TEXT new RegExp(WHITESPACE,'
        class Page:
            def evaluate(self, js):
                script='''let tick=0;
const text=TEXT;
const panel={initialized:true,modalVisible:true,contentList:{custom:[{id:1,content:'旧文案',defaultStatus:true}]}};
global.location={origin:'https://i.zhaopin.com',pathname:'/im/greeting/setting',href:'https://i.zhaopin.com/im/greeting/setting'};
global.document={querySelector:()=>({__vue__:panel}),querySelectorAll:s=>s==='.ivu-message'&&REJECTED?[{getClientRects:()=>[{}],innerText:'内容包含敏感词，请修改后再次保存'}]:[]};
global.setTimeout=f=>{tick++;if(tick===2){panel.contentList.custom.push({id:2,content:WHITESPACE?text.replaceAll(' ','\u0085\u001c\u3000'):text,defaultStatus:false});panel.modalVisible=false}queueMicrotask(f)};
const result=await (EXPRESSION)();console.log(JSON.stringify({...result,tick}));'''
                script=script.replace('REJECTED',str(rejected).lower(),1).replace('WHITESPACE',str(whitespace).lower(),1).replace('TEXT',json.dumps(text),1).replace('EXPRESSION',js,1)
                return json.loads(subprocess.check_output(['node','--input-type=module'],input=script,text=True,timeout=5))
        return site.wait_update(Page(),text)

    def test_actual_projection_waits_for_delayed_server_list_and_preserves_literal_words(self):
        self.run_projection()

    def test_actual_projection_reports_the_observed_business_rejection(self):
        with self.assertRaisesRegex(ValueError,'敏感词'):self.run_projection(rejected=True)

    def test_ack_uses_the_same_unicode_whitespace_normalization_as_comparison(self):
        self.run_projection(whitespace=True)
