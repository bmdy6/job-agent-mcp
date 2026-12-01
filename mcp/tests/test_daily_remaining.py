import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.platform_lock import platform_lock, PlatformBusy
from job_agent.config.collect import CollectSettings
from job_agent.config import Settings
from job_agent.service.daily import summarize, delivery_message
from collections import Counter
from job_agent.daily_policy import select_candidates, batch_groups, collection_complete, finish


class RemainingTests(unittest.TestCase):
    def test_budget_tracks_pages_operations_pacing_and_manual_override(self):
        cfg=CollectSettings(platforms={'boss':{'enabled':True,'daily_page_limit':3}},
                            timeout_margin_seconds=100)
        p=cfg.rate_policy('boss')
        expected=6*sum(p.interval_seconds)/2 + 6/(sum(p.rest_every)/2)*sum(p.rest_seconds)/2+100
        self.assertEqual(cfg.timeout_seconds('boss'),expected)
        cfg.fetch_jd=True
        self.assertGreater(cfg.timeout_seconds('boss'),expected)
        cfg.platform_timeout_seconds=19
        self.assertEqual(cfg.timeout_seconds('boss'),19)

    def test_cross_process_lock_and_release_and_other_platform(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,JOB_AGENT_HOME=home):
            script='from job_agent.browser.platform_lock import platform_lock,PlatformBusy\ntry:\n with platform_lock("boss"): pass\nexcept PlatformBusy: raise SystemExit(75)'
            with platform_lock('boss'):
                with self.assertRaises(PlatformBusy):
                    with platform_lock('boss'): pass
                with platform_lock('zhilian'): pass
                proc=subprocess.run([sys.executable,'-c',script],capture_output=True)
                self.assertEqual(proc.returncode,75,proc.stderr)
            self.assertEqual(subprocess.run([sys.executable,'-c',script]).returncode,0)

    def test_summary_timeout_and_zero_reason(self):
        cfg=Settings()
        report=dict(started_at='test',collection={'platforms':{'boss':{'error':'collection_timeout','pages':2,'last_page':4}}},
            delivery={'boss':dict(sent=0,failed=0,unverified=0,skipped=0,pending=0,reasons={})},
            candidate_counts={'boss':0},planning_exclusions={'boss':{'known_cooldown':9}})
        summarize(report,cfg)
        row=report['summary']['boss']
        self.assertEqual(row['cooldown_excluded'],9)
        self.assertTrue(row['zero_reason'])
        self.assertNotIn('采到第',delivery_message(report)[1])
        self.assertIn('本轮无动作：',delivery_message(report)[1])

    def test_mismatch_only_skips_on_positive_readonly_evidence(self):
        from job_agent.platforms.boss.apply import BossAdapter
        from job_agent.platforms.boss import pages
        from job_agent.browser.base import FakeBrowser, FakePage
        from job_agent.engine.models import Job
        adapter=BossAdapter(FakeBrowser(),{})
        adapter.page=FakePage('p1',{'boss.chat_identity':{'job_id':'wrong'}})
        adapter.space=object()
        adapter.job=Job('boss','target','https://www.zhipin.com/job_detail/target.html')
        for evidence,exception in [(True,pages.NotStarted),(False,pages.PlatformStateError)]:
            with patch('job_agent.platforms.boss.receipt_reader.read_no_outgoing',return_value=evidence) as read:
                with self.assertRaises(exception): adapter._mismatched_chat('mismatch')
                self.assertEqual(read.call_args_list[0].args[1],'target')
                if evidence: self.assertEqual(read.call_args_list[1].args[1],'wrong')
        adapter.message_submitted=True
        with patch('job_agent.platforms.boss.receipt_reader.read_no_outgoing') as read:
            with self.assertRaises(pages.PlatformStateError): adapter._mismatched_chat('mismatch')
            read.assert_not_called()
        adapter.message_submitted=False
        adapter.modal_submitted=True
        with patch('job_agent.platforms.boss.receipt_reader.read_no_outgoing') as read:
            with self.assertRaises(pages.PlatformStateError): adapter._mismatched_chat('mismatch')
            read.assert_not_called()

    def test_readonly_absence_requires_exact_loaded_session_and_no_outgoing(self):
        from job_agent.browser.base import FakePage, FakeSpace
        from job_agent.platforms.boss import pages
        from job_agent.platforms.boss.receipt_reader import read_no_outgoing
        for outgoing,ready,expected in [(False,True,True),(True,True,False),(False,False,False)]:
            data={'current_job_id':'target','current_conversation_id':'session','rows':[]}
            if outgoing: data['rows']=[{'id':'1','job_id':'target','conversation_id':'session','direction':'outgoing'}]
            state=dict(root=True,editor=True,input_empty=True,loading=not ready,visible_messages=len(data['rows']))
            page=FakePage('owned',{'boss.state':{},'boss.list':{'rows':[{'encryptJobId':'target','uniqueId':'session'}]},
                'boss.select_session':True,'boss.chat_identity':{'job_id':'target','conversation_id':'session'},
                'boss.messages':data,'boss.chat_ready':state})
            page.current_url=pages.CHAT_URL
            with patch('job_agent.platforms.boss.receipt_reader.time.sleep'):
                self.assertEqual(read_no_outgoing(FakeSpace('audit',pages=[page]),'target'),expected)
            self.assertTrue(page.closed)
            self.assertFalse(any(a[0] in ('click','fill','press') for a in page.actions))

    def test_collection_busy_never_calls_source(self):
        from job_agent.browser.base import FakeBrowser
        from job_agent.collect.runner import Collector
        from job_agent.store import Store
        from job_agent.store.collection import CollectionRepository
        class Source:
            platform='boss'
            def search(self,*args): raise AssertionError('busy platform accessed')
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,JOB_AGENT_HOME=home):
            with Store(Path(home)/'jobs.sqlite3') as store, platform_lock('boss'):
                result=Collector(FakeBrowser(),[Source()],CollectionRepository(store),
                    CollectSettings(platforms={'boss':{'enabled':True}})).run()
                self.assertEqual(result['platforms']['boss']['error'],'platform_busy')

    def test_resume_wrapper_defers_without_executing_child(self):
        script=Path(__file__).resolve().parents[2]/'scripts/platform-lock.py'
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,JOB_AGENT_HOME=home):
            marker=Path(home)/'child-ran'
            args=[sys.executable,str(script),'boss','--',sys.executable,'-c',
                'from pathlib import Path; Path('+repr(str(marker))+').touch()']
            with platform_lock('boss'):
                proc=subprocess.run(args,capture_output=True)
                self.assertEqual(proc.returncode,75)
                self.assertFalse(marker.exists())
            self.assertEqual(subprocess.run(args).returncode,0)
            self.assertTrue(marker.exists())


class PolicyTest(unittest.TestCase):
    def test_priority_activity_pause_and_budget(self):
        cfg = Settings().engine
        cfg.minimum_hr_activity = 'today'
        rows = [dict(id=i, platform=p, hr_activity=a, legacy_score=s)
                for i, p, a, s in [(1, 'boss', 'today', 1),
                                  (2, 'boss', 'today', 9),
                                  (3, 'zhilian', 'today', 99),
                                  (4, 'boss', 'unknown', 100)]]
        chosen, counts = select_candidates(rows, cfg, cutoff=2, remaining={'boss':1,'zhilian':9},
                                   blocked=(), scores={})
        self.assertEqual([j['id'] for j in chosen], [2])
        self.assertEqual(counts, {'boss':2, 'zhilian':1})
        self.assertEqual(select_candidates(rows[:1], cfg, cutoff=1,
                         remaining={'boss':9}, blocked={'boss'}, scores={})[0], [])

    def test_attachment_groups_share_acceptance_cap(self):
        cfg = Settings().engine
        cfg.platforms['boss'].attachment_name = 'resume.pdf'
        cfg.platforms['zhilian'].attachment_name = 'resume.pdf'
        consumed = Counter()
        rows = [dict(id=i, platform=p) for i,p in [(1,'boss'),(2,'zhilian'),(3,'boss')]]
        batches, used = batch_groups(rows, cfg, blocked=(), consumed=consumed, cap=1)
        self.assertEqual(batches, [[1,2]])
        self.assertEqual(consumed, Counter())
        self.assertEqual(batch_groups(rows, cfg, blocked=(), consumed=used, cap=1)[0], [])
        cfg.platforms['zhilian'].attachment_name = ''
        self.assertEqual(batch_groups(rows[:2], cfg, blocked=(), consumed=Counter())[0], [[1],[2]])

    def test_collection_budget_and_next_step(self):
        cfg = Settings()
        for reason, complete, status in [('daily_limit', True, 'completed'),
                                         ('platform_busy', False, 'deferred'),
                                         ('login_required', False, 'completed'),
                                         ('page_structure', False, 'failed')]:
            report = {'collection':{'platforms':{'boss':{'error':reason}}}}
            self.assertEqual(collection_complete(report['collection']), complete)
            self.assertEqual(finish(report, cfg, retry_pending=False, cooling={})[0], status)
        report = {'collection':{'platforms':{'boss':{'budget_exhausted':True}}}}
        self.assertEqual(finish(report,cfg,retry_pending=False,cooling={}), ('deferred','collection_pending'))

    def test_active_window_and_unknown_cooldown(self):
        from job_agent.daily_policy import delivery_blocks
        from job_agent.service.daily_schedule import active
        from datetime import datetime
        cfg = Settings()
        self.assertTrue(active(cfg, datetime(2026,1,1,10).timestamp()))
        self.assertFalse(active(cfg, datetime(2026,1,1,23).timestamp()))
        cfg.engine.stop_on_unverified = True
        blocked, _, cooling = delivery_blocks(cfg, {}, {}, {'boss':(1,100)}, 101)
        self.assertIn('boss', blocked)
        self.assertEqual(cooling['boss'], 'unverified_cooldown')
        self.assertNotIn('boss', delivery_blocks(cfg, {}, {}, {'boss':(1,100)}, 9999)[0])


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from pathlib import Path
        from datetime import datetime
        from unittest.mock import patch
        from job_agent.store import SQLiteDeliveryStore
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Settings(daily={'enabled':True, 'deliver_enabled':True},
                            engine={'dry_run':False, 'live_send_enabled':True,
                                    'platforms':{'boss':{'enabled':True,'greeting':'hello','greeting_max_length':100}}})
        self.now = datetime.now().astimezone()
        self.store_factory = SQLiteDeliveryStore

    def run_daily(self, **kwargs):
        from job_agent.service.daily import daily_once
        return daily_once(config=self.cfg, clock=lambda:self.now,
                          store_factory=self.store_factory, **kwargs)

    def job(self, store):
        return store.upsert_job(platform='boss',platform_job_id='fixture',
                                url='https://example.test/job', company='Synthetic Company',title='Engineer')

    def test_post_collection_interruption_preserves_cursor_and_skips_recollection(self):
        from unittest.mock import patch
        from job_agent.store.state import read_run
        def collect():
            with self.store_factory(self.home/'jobs.sqlite3',dry_run=False) as store:
                self.job(store)
            return {'platforms':{'boss':{'new':1}},'failed':0}
        with patch('job_agent.service.daily.send_summary',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_daily(collect_fn=collect)
        report = read_run('daily',self.home)
        self.assertTrue(report['collection_complete'])
        self.assertEqual(report['status'],'interrupted')
        self.cfg.daily.deliver_enabled=False
        result=self.run_daily(collect_fn=lambda: self.fail('must not recollect'))
        self.assertTrue(result['resumed'])
        self.assertEqual(result['old_cutoff_id'],0)

    def test_before_effect_batch_and_run_are_durable_and_unknown_never_replayed(self):
        from job_agent.engine.models import Status, Reason
        from job_agent.store.state import read_run
        from job_agent.observability import current_run_id
        self.cfg.daily.collect_enabled=False
        with self.store_factory(self.home/'jobs.sqlite3',dry_run=False) as store:
            jid=self.job(store)
        calls=[]
        from job_agent.engine.adapters import FakeAdapter
        adapter=FakeAdapter(receipt=False)
        def unknown(store, config, token, **kwargs):
            # Separate connection proves commit before crossing the effect boundary.
            report=read_run('daily', self.home)
            self.assertEqual(report['run_id'],current_run_id())
            self.assertIn(token,report['batches']['boss'])
            with self.store_factory(self.home/'jobs.sqlite3',dry_run=False) as reader:
                self.assertEqual(reader.get_batch(token)['status'],'pending')
            store.confirm_batch(token,config=config.engine.model_dump(),daily=True)
            store.prepare_run(config.engine.model_dump(),batch_token=token)
            job=store.execution_jobs(token)[0]
            store.update(job,Status.UNVERIFIED,Reason.INTERRUPTED,self.now.timestamp())
            with self.store_factory(self.home/'jobs.sqlite3',dry_run=False) as reader:
                self.assertEqual(reader.records()[0].status,Status.UNVERIFIED)
            adapter.send_greeting('synthetic greeting')
            calls.append(jid)  # Synthetic effect; the final receipt never arrives.
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_daily(confirm_fn=unknown)
        report=read_run('daily', self.home)
        self.assertEqual(report['status'],'interrupted')
        with self.store_factory(self.home/'jobs.sqlite3',dry_run=False) as reader:
            self.assertEqual(reader.records()[0].reason,Reason.INTERRUPTED)
        self.run_daily(confirm_fn=lambda *a,**kw:self.fail('unknown outcome replayed'))
        self.assertEqual(calls,[jid])
        self.assertEqual(adapter.calls,['send_greeting'])

    def test_notification_failure_retains_business_report_and_run_id(self):
        from unittest.mock import patch
        from job_agent.store.state import read_run
        self.cfg.daily.deliver_enabled=False
        with patch('job_agent.service.daily.send',side_effect=RuntimeError('synthetic failure')):
            result=self.run_daily(collect_fn=lambda:{'platforms':{},'failed':0})
        report=read_run('daily',self.home)
        self.assertEqual(report['run_id'],result['run_id'])
        self.assertEqual(report['notifications']['collection_error'],'RuntimeError')
        self.assertTrue(report['collection_complete'])
        self.assertEqual(report['status'],'completed')

    def test_injected_control_stops_before_collection_without_changing_persisted_mode(self):
        from job_agent.store.runtime_control import mode
        class Paused:
            def hold(self, task):
                return {'status':'deferred','reason_code':'automation_paused'}
        result=self.run_daily(control=Paused(), collect_fn=lambda:self.fail('paused'))
        self.assertEqual(result['reason_code'],'automation_paused')
        self.assertEqual(mode(),'running')
        self.assertFalse((self.home/'jobs.sqlite3').exists())
