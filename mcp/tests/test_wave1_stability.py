"""Offline regressions for the December 4 reliability failures."""
import json
import subprocess
import unittest
from unittest.mock import patch
import test_engine as engine_tests
import test_adapters_boss_zhilian as adapter_tests
import test_daily_per_platform_stage as daily_tests
from job_agent.engine.models import Job, Status, Reason
from job_agent.platforms.session import SESSION_JS
from job_agent.platforms.boss import pages


class CircuitTest(unittest.TestCase):
    def test_platform_local_stop_and_untouched_pending(self):
        case=engine_tests.EngineTest(); case.setUp(); self.addCleanup(case.doCleanups)
        case.cfg.stop_on_unverified=False
        case.cfg.platforms['zhilian']=case.cfg.platforms['boss'].model_copy()
        engine=case.make_engine()
        from job_agent.engine.adapters import FakeAdapter
        engine.adapters['zhilian']=FakeAdapter()
        jobs=case.jobs(5)+[Job('zhilian','healthy','https://example.invalid/healthy')]
        engine.enqueue(jobs)
        def deliver(job,*args,**kwargs):
            engine._record_outcome(job,Status.UNVERIFIED if job.platform=='boss' else Status.SENT,
                              Reason.EFFECT_ERROR if job.platform=='boss' else Reason.NONE)
        with patch.object(engine,'_deliver',side_effect=deliver): engine.run()
        records=sorted(case.store.records(),key=lambda r:(r.job.platform!='boss',r.job.job_id))
        self.assertEqual([r.status for r in records[:5]], [Status.UNVERIFIED]*3+[Status.PENDING]*2)
        self.assertTrue(all(r.reason==Reason.NONE and r.attempted_at is None for r in records[3:5]))
        self.assertEqual(records[-1].status,Status.SENT)
        self.assertEqual(engine.platform_stops,{'boss':'consecutive_unverified_stop'})
        self.assertEqual(len(case.store.list_deliveries()),4)

    def test_sent_resets_and_skips_do_not_increment(self):
        case=engine_tests.EngineTest();case.setUp();self.addCleanup(case.doCleanups)
        case.cfg.stop_on_unverified=False
        engine=case.make_engine();engine.enqueue(case.jobs(8))
        outcomes=iter([Status.FAILED,Status.SKIPPED,Status.SENT,Status.FAILED,Status.UNVERIFIED,Status.SKIPPED,Status.FAILED])
        def deliver(job,*args,**kwargs):engine._record_outcome(job,next(outcomes),Reason.PRECHECK_ERROR)
        with patch.object(engine,'_deliver',side_effect=deliver):engine.run()
        self.assertEqual(case.store.records()[-1].status,Status.PENDING)
        self.assertEqual(case.store.records()[-2].status,Status.FAILED)

    def test_configurable_threshold(self):
        case=engine_tests.EngineTest();case.setUp();self.addCleanup(case.doCleanups)
        case.cfg.stop_on_unverified=False
        case.cfg.max_consecutive_unverified=2
        case.adapter.receipt=False
        engine=case.make_engine();engine.enqueue(case.jobs(4))
        def fail(job,*args,**kwargs):engine._record_outcome(job,Status.FAILED,Reason.PRECHECK_ERROR)
        with patch.object(engine,'_deliver',side_effect=fail):engine.run()
        self.assertEqual([r.status for r in case.store.records()],[Status.FAILED]*2+[Status.PENDING]*2)


class CollectionTest(unittest.TestCase):
    def test_transient_collection_error_keeps_saved_jobs_deliverable(self):
        for code in ('page_timeout','collection_timeout','risk_control','login_required','ego_connection_error'):
            with self.subTest(code=code):
                case=daily_tests.PerPlatformStageTest();case.setUp()
                try:
                    old=case.job('51job','saved')
                    def confirm(store,cfg,token,**kw):
                        store.confirm_batch(token,config=cfg.engine.model_dump(),daily=True)
                        store.prepare_run(cfg.engine.model_dump(),batch_token=token)
                        for job in store.execution_jobs(token):store.update(job,Status.SENT,Reason.NONE)
                        store.complete_batch(token)
                    from job_agent.service.daily import daily_once
                    result=daily_once(config=case.cfg,collect_fn=lambda:{'platforms':{'51job':{'error':code}},'failed':1},confirm_fn=confirm)
                    self.assertEqual(old in result['selected'],code in {'page_timeout','collection_timeout'})
                finally:case.doCleanups()


class ProjectionTest(unittest.TestCase):
    def project(self,code,text,selector='dialog',path='/'):
        setup='''const text=TEXT, selector=SELECTOR;
const e={innerText:text,getClientRects:()=>[{}],matches:s=>selector!=='dialog'&&s.includes(selector)};
const getComputedStyle=()=>({visibility:'visible',display:'block',pointerEvents:'auto'});
const location={pathname:PATH,hostname:'www.example.test'};
const document={title:'',body:{innerText:text},querySelectorAll:s=>
 s.startsWith('[role=dialog]')||s.startsWith('.dialog-wrap')?[e]:[]};
'''.replace('TEXT',json.dumps(text)).replace('SELECTOR',json.dumps(selector)).replace('PATH',json.dumps(path))
        expression=code if code.startswith('(async') else '('+code+')()'
        return json.loads(subprocess.check_output(['node','-e',setup+'(async()=>{console.log(JSON.stringify(await '+expression+'));})();'],text=True,timeout=5))

    def test_sms_login_and_real_risk(self):
        code=SESSION_JS.replace('PLATFORM','"nowcoder"').replace('HOSTS','["www.example.test"]').replace('SESSION_PROJECTION','logged_in=true;')
        for text in ('请输入手机验证码','登录 获取验证码','密码登录'):
            d=self.project(code,text);self.assertTrue(d['login']);self.assertFalse(d['risk'])
        for text,selector,path in [('安全验证','dialog','/'),('操作频繁','dialog','/'),('登录 获取验证码','.geetest_panel','/'),('登录 获取验证码','[class*=captcha]','/'),('登录','.nc-container','/'),('登录','iframe[src*=captcha]','/'),('登录','.verify-wrap','/'),('人机验证','dialog','/'),('滑块','dialog','/'),('点选','dialog','/'),('行为验证','dialog','/'),('访问受限','dialog','/'),('请求过于频繁','dialog','/'),('账号异常','dialog','/'),('登录','dialog','/verify'),('登录','dialog','/captcha')]:
            self.assertTrue(self.project(code,text,selector,path)['risk'])

    def test_boss_modal_projections(self):
        for text,kind in [('今日沟通次数已达上限','daily_limit'),('沟通已达上限','daily_limit'),('升级VIP','contact_blocked'),('简历未完善','contact_blocked'),('继续沟通','contact_blocked')]:
            self.assertEqual(self.project(pages.CONTACT_STATE_JS,text)['kind'],kind)
            with self.assertRaises(pages.PlatformStateError):pages.guard(self.project(pages.STATE_JS,text))

    def test_contact_modal_fails_fast_without_replaying(self):
        case=adapter_tests.Adapters()
        for kind in ('daily_limit','contact_blocked'):
            a,p=case.make(case.cases[0]);p.responses['boss.contact_state']={'kind':kind}
            p.click=lambda s: p.actions.append(('click',s))
            with patch('job_agent.platforms.boss.apply.sleep') as sleep:
                with self.assertRaises(pages.PlatformStateError):a.send_greeting('全文')
                sleep.assert_not_called()
            self.assertEqual([x for x in p.actions if x[0]=='click'],[('click',pages.START)])

    def test_slow_navigation_gets_fifteen_seconds(self):
        case=adapter_tests.Adapters();a,p=case.make(case.cases[0])
        p.click=lambda s:p.actions.append(('click',s))
        from job_agent.browser.base import PageTimeout
        with patch('job_agent.platforms.boss.apply.monotonic',side_effect=[0,11,16]), patch('job_agent.platforms.boss.apply.sleep') as sleep:
            with self.assertRaises(PageTimeout):a.send_greeting('全文')
            self.assertEqual(sleep.call_count,1)
