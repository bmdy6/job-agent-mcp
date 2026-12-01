"""Offline regressions for daily operational failures; never touches owner state."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.observability import report_error, run_scope


class AlertOpsTest(unittest.TestCase):
    def test_expected_not_started_does_not_alert(self):
        from job_agent.platforms.boss.pages import NotStarted
        with patch('job_agent.observability._alert') as alert:
            report_error(NotStarted('target unreadable'), platform='boss', stage='delivery')
        alert.assert_not_called()

    def test_same_reason_once_per_local_day_despite_frames_and_recovery(self):
        from job_agent.observability import recover_alerts
        cfg=Settings(notify={'enabled':True,'channels':{'tg':{'type':'telegram','enabled':True,'chat_id':'test'}}})
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,JOB_AGENT_HOME=tmp), patch('job_agent.notify.send_one',return_value={'success':True}) as send:
            for hour in (0,3,10):
                with patch('job_agent.observability.time.time',return_value=1795996800+hour*3600),run_scope('daily'):
                    error=RuntimeError('private content')
                    error.code='test_failure'
                    report_error(error,platform='boss',stage='delivery',config=cfg)
                    recover_alerts(cfg,'boss')
            self.assertEqual(send.call_count,1)
            with patch('job_agent.observability.time.time',return_value=1796083200),run_scope('daily'):
                error=ValueError('different private content');error.code='test_failure'
                report_error(error,platform='boss',stage='fetch',config=cfg)
            self.assertEqual(send.call_count,2)

    def test_failed_daily_alert_retries_same_outbox_message_across_runs(self):
        from job_agent.store import Store
        cfg=Settings(notify={'enabled':True,'channels':{'tg':{'type':'telegram','enabled':True,'chat_id':'test'}}})
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,JOB_AGENT_HOME=tmp),patch('job_agent.notify.channel_identity',return_value='fixture'),patch('job_agent.notify._attempts',side_effect=[{'success':False,'error_code':'transport'},{'success':True},{'success':True}]) as send:
            for _ in range(3):
                with run_scope('daily',fresh=True):
                    error=RuntimeError('private');error.code='test_failure'
                    report_error(error,platform='boss',stage='delivery',config=cfg)
            self.assertEqual(send.call_count,2)
            with Store() as store:
                outbox=[r for r in store.notifications() if r['kind']=='user']
                self.assertEqual(len(outbox),1)
                self.assertEqual(outbox[0]['status'],'sent')

    def test_sigterm_state_and_no_alert(self):
        from job_agent.lifecycle import Terminated
        from job_agent.service.daily import daily_once
        from job_agent.store.state import read_run
        cfg=Settings(daily={'enabled':True,'deliver_enabled':False})
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,JOB_AGENT_HOME=tmp),patch('job_agent.observability._alert') as alert:
            with self.assertRaises(Terminated):
                daily_once(config=cfg,collect_fn=lambda:(_ for _ in ()).throw(Terminated()))
            state=read_run('daily',Path(tmp))
            self.assertEqual(state['status'],'terminated')
            self.assertEqual(state['reason_code'],'terminated')
            self.assertNotIn('last_failure',state)
            alert.assert_not_called()

    def test_launcher_sigterm_uses_distinct_control_exception(self):
        from job_agent.lifecycle import Terminated
        spec=importlib.util.spec_from_file_location('daily_launch',Path(__file__).resolve().parents[2]/'scripts/daily-launch.py')
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        with patch.object(mod.signal,'signal') as handler,patch('job_agent.cli.main',return_value=0):
            mod.main()
        with self.assertRaises(Terminated):handler.call_args.args[1](15,None)

class BrowserReasonTest(unittest.TestCase):
    def test_browser_code_includes_safe_operation_and_step_never_payload(self):
        import json
        import subprocess
        from job_agent.browser.ego import EgoBrowser
        from job_agent.browser.base import BrowserError
        payload={'ok':False,'code':'browser_error','step':'target_recheck','message':'PRIVATE'}
        proc=subprocess.CompletedProcess([],0,'__JOB_AGENT_RESULT__'+json.dumps(payload),'')
        with patch('job_agent.browser.ego.subprocess.run',return_value=proc):
            with self.assertRaises(BrowserError) as error:
                EgoBrowser(keepalive_seconds=0)._call({'op':'page','method':'fill'})
        self.assertEqual(error.exception.code,'browser_fill_target_recheck')
        self.assertNotIn('PRIVATE',str(error.exception))

class QueueOpsTest(unittest.TestCase):
    def test_terminated_effect_stays_unknown_and_never_replays(self):
        from test_engine import EngineTest
        from job_agent.lifecycle import Terminated
        from job_agent.engine.models import Status,Reason
        fixture=EngineTest();fixture.setUp()
        try:
            fixture.engine.enqueue(fixture.jobs(2))
            with patch.object(fixture.adapter,'send_greeting',side_effect=Terminated()):
                with self.assertRaises(Terminated):fixture.engine.run()
            first=fixture.store.records()[0]
            self.assertEqual((first.status,first.reason),(Status.UNVERIFIED,Reason.INTERRUPTED))
            fixture.make_engine().run()
            self.assertEqual(fixture.store.records()[0].status,Status.UNVERIFIED)
            self.assertNotIn('send_greeting',fixture.adapter.calls)
        finally:fixture.doCleanups()

    def test_zhilian_browser_failure_skips_only_affected_job(self):
        from job_agent.config.engine import EngineSettings
        from job_agent.engine.models import Job,Status
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.engine.adapters import FakeAdapter
        from job_agent.engine.preflight import FakePreflight
        from job_agent.engine.spaces import FakeTaskSpaces
        from job_agent.store import SQLiteDeliveryStore
        from job_agent.browser.base import BrowserError
        with tempfile.TemporaryDirectory() as tmp,SQLiteDeliveryStore(Path(tmp)/'queue.sqlite3') as store:
            cfg=EngineSettings(stop_on_unverified=False,platforms={'zhilian':{'enabled':True,'greeting':'test','greeting_max_length':10,'interval_seconds':0,'daily_limit':10}})
            adapter=FakeAdapter()
            engine=DeliveryEngine(store,cfg,{'zhilian':adapter},FakePreflight(),FakeTaskSpaces(),clock=lambda:1800000000,sleep=lambda _:None)
            engine.enqueue([Job('zhilian',str(i),'https://example.invalid/'+str(i)) for i in range(2)])
            with patch.object(adapter,'send_greeting',side_effect=[BrowserError('gesture failed'),None]):engine.run()
            self.assertEqual([r.status for r in store.records()],[Status.UNVERIFIED,Status.SENT])


class DailyCollectionResumeTest(unittest.TestCase):
    def test_budget_deferred_collection_is_not_marked_completed_for_today(self):
        from job_agent.service.daily import daily_once
        cfg=Settings(daily={'enabled':True,'deliver_enabled':False})
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,JOB_AGENT_HOME=tmp):
            calls=[]
            def collect():
                calls.append(1)
                return {'failed':0,'platforms':{'boss':{'pages':2,'jobs':60,'lists_deferred':True,'budget_exhausted':True}}}
            first=daily_once(config=cfg,collect_fn=collect)
            second=daily_once(config=cfg,collect_fn=collect)
            self.assertFalse(first['collection_complete'])
            self.assertEqual(first['status'],'deferred')
            self.assertEqual(first['reason_code'],'collection_pending')
            self.assertFalse(second.get('already_completed',False))
            self.assertEqual(len(calls),2)

class ReasonCodeAuditTest(unittest.TestCase):
    def test_audit_counts_window_and_hides_unrecognized_error_tokens(self):
        import json
        spec=importlib.util.spec_from_file_location('ops_codes',Path(__file__).resolve().parents[2]/'scripts/ops-reason-codes.py')
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'daily.log'
            path.write_text('2026-11-25 10:00:00 {"reason_code":"attachment"}\n2026-11-28 10:00:00 {"reason_code":"not_started"}\n{"error":"PRIVATE_SECRET_TOKEN"}\n')
            result=mod.count_codes([path],'2026-11-26','2026-11-30')
        self.assertEqual(result['counts']['not_started'],1)
        self.assertNotIn('attachment',result['counts'])
        self.assertNotIn('PRIVATE_SECRET_TOKEN',json.dumps(result))
        self.assertEqual(sum(result['counts'].values()),2)
