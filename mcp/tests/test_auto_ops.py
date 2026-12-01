"""All ops acceptance uses isolated schema-v7 stores and external substitutes."""
import base64
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from job_agent.config import Settings
from job_agent.store import Store, SQLiteDeliveryStore
from job_agent.ops.check import collect, diagnostics, problem, render, deployment_health
from job_agent.ops.controller import Controller, run_check, poll, drain, state, deploy_main, launch_fixer, lock
from job_agent.ops.github import GitHub, GitHubRemoteError, merge_gate, protected
from job_agent.ops.replies import pending, funnel, render as reply_table

ROOT=Path(__file__).resolve().parents[2]
AT=datetime(2026,11,30,21,30,tzinfo=timezone.utc).timestamp()  # Monday, UTC policy in tests.
SHA='a'*40; BASE='b'*40; MERGE='c'*40


def stamp(at): return datetime.fromtimestamp(at,timezone.utc).isoformat()


def issue_fixture(number, fingerprint, repository='owner/repo', actor_id=18):
    return {'number':number,'body':f'<!-- job-agent-ops:{fingerprint} -->',
            'repository_url':f'https://api.github.com/repos/{repository}','user':{'id':actor_id}}


def pr_fixture():
    return dict(number=17,state='open',draft=False,mergeable=True,mergeable_state='clean',
        author_association='OWNER',labels=[{'name':'auto-ops'}],body='Closes '+'#'+str(9),
        head={'sha':SHA,'repo':{'full_name':'owner/repo'}},
        base={'sha':BASE,'ref':'main','repo':{'full_name':'owner/repo'}},
        additions=1,deletions=0,changed_files=1)


def evidence_fixture(findings=None):
    result={'version':1,'head':SHA,'base':BASE,'findings':findings or []}
    body='<!-- job-agent-review-result:'+base64.b64encode(json.dumps(result).encode()).decode()+' -->'
    return ([{'filename':'example.py','additions':1,'deletions':0}],
        [{'id':1,'name':'CI gate','head_sha':SHA,'status':'completed','conclusion':'success','app':{'slug':'github-actions'}}],
        [{'body':body,'user':{'login':'github-actions[bot]','type':'Bot'}}],[],
        {'sha':SHA,'state':'success','statuses':[],'total_count':0},BASE)


class OpsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.home=Path(self.tmp.name)
        env=patch.dict(os.environ,JOB_AGENT_HOME=str(self.home)); env.start(); self.addCleanup(env.stop)
        self.store=SQLiteDeliveryStore(self.home/'jobs.sqlite3',dry_run=False); self.addCleanup(self.store.close)
        self.config=Settings(engine={'timezone':'UTC'},notify={'enabled':True,'draft_reply':True,
            'channels':{'tg':{'type':'telegram','enabled':True,'chat_id':'substitute'}}},
            ops={'gate':{'mode':'github'},'replies':True,'deploy':True,'enabled':True,'repository':'owner/repo','repo_path':str(ROOT)})
        (self.home/'qa.yaml').write_text('现居城市: 目前在深圳。\n到岗时间: 确认后两周内。\n')
        self.store.save_run('heartbeat',{'started_at':AT})
        self.store.connection.execute("UPDATE runs SET updated_at=? WHERE kind='heartbeat'",(stamp(AT),))

    def job(self,p='boss',key='one'):
        return self.store.upsert_job(platform=p,platform_job_id=key,url='https://example.invalid/job',company='示例公司',title='AI 应用开发')

    def enabled(self,p='boss'):
        from job_agent.config.engine import PlatformSettings
        self.config.engine.platforms[p]=PlatformSettings(enabled=True,greeting_max_length=100)

    def reasons(self,at=AT,**kwargs):
        return {p['reason_code'] for p in collect(self.store,self.config,self.home,at,free_mb=9999,**kwargs)['problems']}

    def test_workday_due_and_disabled_platforms(self):
        self.enabled()
        self.assertTrue({'no_attempt','zero_success','coverage_gap'}<=self.reasons())
        self.assertNotIn('zero_success',self.reasons(AT-3600))
        self.assertNotIn('coverage_gap',self.reasons(AT-86400))  # Sunday
        report=collect(self.store,self.config,self.home,AT,free_mb=9999)
        text=render(report)
        self.assertIn('已停用：11-26',text); self.assertIn('仅采集',text)
        self.assertNotIn('heartbeat_stale',self.reasons())

    def test_zero_success_two_workdays_skips_weekend(self):
        self.enabled(); jid=self.job()
        self.store.record_delivery(jid,status='failed',created_at=stamp(AT))
        self.assertNotIn('no_attempt',self.reasons())
        # Friday success breaks the Monday/Friday two-workday gap.
        self.store.record_delivery(jid,status='sent',created_at=stamp(AT-3*86400))
        self.assertNotIn('coverage_gap',self.reasons())
        self.assertIn('zero_success',self.reasons())
        self.store.record_delivery(jid,status='sent',created_at=stamp(AT-60))
        self.assertNotIn('zero_success',self.reasons())

    def test_superseded_interrupted_marker_is_not_unknown_or_actionable(self):
        jid=self.job()
        self.store.record_delivery(jid,status='unverified',reason_code='interrupted',created_at=stamp(AT-200))
        self.store.record_delivery(jid,status='sent',created_at=stamp(AT-100))
        k=self.job(key='two')
        self.store.record_delivery(k,status='unverified',reason_code='interrupted',created_at=stamp(AT-50))
        report=collect(self.store,self.config,self.home,AT,free_mb=10**6)
        row=next(r for r in report['platforms'] if r['platform']=='boss')
        self.assertEqual((row['sent'],row['unknown']),(1,1))
        interrupted=[p for p in report['problems'] if p['reason_code']=='interrupted']
        self.assertTrue(all(p.get('count',1)==1 for p in interrupted))
        self.store.record_delivery(k,status='sent',created_at=stamp(AT-10))
        self.assertNotIn('interrupted',self.reasons())

    def test_heartbeat_daily_monitor_disk_and_deploy_rules(self):
        self.config.daily.enabled=True
        self.store.save_run('daily',{'started_at':AT-200*60,'last_progress_at':AT-180*60,'status':'running'})
        self.store.save_run('monitor',{'platforms':{'boss':{'count':3,'reason_code':'page_structure'}}})
        self.store.connection.execute("UPDATE runs SET updated_at=? WHERE kind='heartbeat'",(stamp(AT-901),))
        report=collect(self.store,self.config,self.home,AT,free_mb=1)
        codes={p['reason_code'] for p in report['problems']}
        self.assertTrue({'heartbeat_stale','daily_stale','disk_low','page_structure'}<=codes)
        folder=self.home/'deployments'/'one'; folder.mkdir(parents=True)
        (self.home/'deployment-state.json').write_text(json.dumps({'history':['one']}))
        (folder/'outcome.json').write_text('{}')
        self.assertEqual(deployment_health(self.home),'failed')
        self.assertIn('deployment_unhealthy',self.reasons())
        (folder/'outcome.json').write_text(json.dumps({'status':'deployed','health':{'ok':True}}))
        self.assertNotIn('deployment_unhealthy',self.reasons())
        self.store.save_run('daily',{'started_at':AT-10,'status':'completed'})
        self.assertNotIn('daily_stale',self.reasons())
        self.store.save_run('monitor',{'platforms':{'boss':{'count':20,'reason_code':'cooldown'}}})
        self.assertNotIn('cooldown',self.reasons())

    def test_platform_of_persisted_daily_collection_failure(self):
        code = 'browser_error'
        stats = {'nowcoder': {'error': code}, 'boss': {'error': 'collection_timeout'}}
        daily = dict(status='failed', current_step='followup', reason_code=code,
                     collection={'platforms': stats})
        cases = [
            ('daily', {}, 'nowcoder'),
            ('daily', {'collection': {'platforms': {**stats, 'zhilian': {'error': code}}}}, 'all'),
            ('daily', {'platform': 'boss', 'stage': 'delivery'}, 'boss'),
            ('daily', {'error': 'BrowserError', 'stage': 'followup'}, 'all'),
            ('daily', {'errors': [{'platform': 'boss', 'error': code}]}, 'all'),
            ('daily', {'collection': {'platforms': {'unexpected': {'error': code}}}}, 'all'),
            ('daily', {'collection': {'platforms': []}}, 'all'),
            ('daily', {'collection': {}, 'last_failure': {'platform': 'nowcoder'}}, 'all'),
            ('delivery', {}, 'all'),
        ]
        for index, (kind, fields, expected) in enumerate(cases):
            with self.subTest(kind=kind, fields=fields):
                at = AT + index
                self.store.save_run(kind, {**daily, **fields, 'finished_at': stamp(at)}, run_id=f'fixture-{index}')
                report = collect(self.store, self.config, self.home, at, since=at, free_mb=9999)
                findings = [item for item in report['incidents'] if item['reason_code'] == code]
                self.assertEqual([(item['platform'], item['location'], item['count']) for item in findings],
                                 [(expected, 'unknown', 1)])

    def test_reason_frequency_config_and_safe_logs_alerts(self):
        jid=self.job()
        for i in range(3): self.store.record_delivery(jid,status='unverified',reason_code='receipt_unknown',created_at=stamp(AT-i))
        self.assertIn('receipt_unknown',self.reasons())
        self.config.ops.rules.actionable=[]
        self.assertNotIn('receipt_unknown',self.reasons())
        self.config.ops.rules.actionable=['custom_failure']
        folder=self.home/'logs'; folder.mkdir()
        raw={'time':stamp(AT),'reason_code':'custom_failure','platform':'boss','run_id':'safe',
            'location':'mcp/job_agent/service/daily.py:18','body':'PRIVATE HR NAME',
            'message':'https://private.invalid/full?token=SECRET'}
        (folder/'daily.log').write_text('\n'.join(json.dumps(raw) for _ in range(3)))
        p=collect(self.store,self.config,self.home,AT,free_mb=9999)['problems']
        self.assertIn('custom_failure',{v['reason_code'] for v in p})
        self.assertNotIn('PRIVATE',json.dumps(p)); self.assertNotIn('SECRET',json.dumps(p))
        self.assertEqual(problem('boss','x','mcp/job_agent/service/daily.py:1')['fingerprint'],
            problem('boss','x','mcp/job_agent/service/daily.py:99')['fingerprint'])
        self.store.enqueue_notification('alert:one','tg','','PRIVATE',kind='alert')
        self.store.connection.execute("UPDATE notifications SET created_at=?,receipt=?",(stamp(AT),json.dumps({'reason_code':'custom_failure','platform':'boss'})))
        self.assertEqual(len(collect(self.store,self.config,self.home,AT,free_mb=9999)['alerts']),1)

    def test_user_required_not_dispatched_and_unknown_reason_not_automatic(self):
        self.store.save_run('monitor',{'platforms':{'boss':{'count':3,'reason_code':'login_required'}}})
        report=collect(self.store,self.config,self.home,AT,free_mb=9999)
        control=Controller(self.store,self.config,self.home,github=Mock())
        control.discover(report,AT)
        self.assertEqual({i['owner'] for i in control.data['items'].values()},{'user'})
        row = self.store.notifications()[0]
        self.assertIn('需要你处理', row['title'])
        self.assertIn('具体 Ego 空间尚未确认', row['body'])

    def test_pending_qa_without_paid_call_and_outbound_removal(self):
        jid=self.job(); self.store.record_delivery(jid,status='sent',created_at=stamp(AT-100))
        self.store.add_reply(jid,message_id='in',direction='inbound',body='现在在哪里，什么时候到岗？',occurred_at=stamp(AT-50),chat_url='https://example.invalid/chat')
        self.store.connection.execute("UPDATE replies SET classification='question'")
        with patch('job_agent.service.scoring.request_completion',side_effect=AssertionError('no model')) as api:
            rows=pending(self.store,self.config)
            self.assertEqual(len(rows),1); self.assertIn('深圳',rows[0]['draft']); self.assertIn('两周',rows[0]['draft'])
            self.assertIn('https://example.invalid/chat',reply_table(rows)); api.assert_not_called()
        from job_agent.monitor.repository import ingest
        from job_agent.platforms.base import ReplyEvent
        events=[ReplyEvent('boss','out','one','','','outgoing','已经回答',AT-20)]
        self.assertEqual(ingest(self.store,'boss',events),1)
        self.assertEqual(ingest(self.store,'boss',events),0)
        self.assertEqual(pending(self.store,self.config),[])
        self.store.add_reply(jid,message_id='new',direction='inbound',body='请问能来吗？',occurred_at=stamp(AT))
        self.store.connection.execute("UPDATE replies SET classification='question' WHERE message_id='new'")
        self.assertEqual(len(pending(self.store,self.config)),1)

    def test_synthetic_excerpt_and_later_rejection_not_pending(self):
        jid=self.job()
        for i,(origin,excerpt) in enumerate([('application_status',False),('platform',True)]):
            self.store.add_reply(jid,message_id=str(i),direction='inbound',body='发简历',id_origin=origin,is_excerpt=excerpt)
        self.assertEqual(pending(self.store,self.config),[])
        self.store.add_reply(jid,message_id='good',direction='inbound',body='请发简历',occurred_at=stamp(AT-10))
        self.store.add_reply(jid,message_id='end',direction='inbound',body='经验不符合岗位要求',occurred_at=stamp(AT))
        self.assertEqual(pending(self.store,self.config),[])

    def test_questionnaire_precedes_rejection_and_resume_request(self):
        from job_agent.service.reply_classification import rule
        for body in ['请回答以下几个问题，回答完附简历。经验不符合将不安排面试。',
                     '以下是岗位要求，请回复下列问题并发送简历', '请回答几个问题后附简历']:
            self.assertEqual(rule(body)['category'],'question')
        self.assertEqual(rule('您的经验不符合招聘要求')['category'],'rejection')
        self.assertEqual(rule('请发简历')['category'],'resume_request')

    def test_funnel_unique_jobs_reply_classes_and_cohort_rate(self):
        j=self.job(); k=self.job(key='two')
        self.store.record_delivery(j,status='sent',created_at=stamp(AT-100))
        self.store.record_delivery(j,status='sent',created_at=stamp(AT-90))
        self.store.record_delivery(k,status='sent',created_at=stamp(AT-8*86400))
        self.store.add_reply(j,message_id='q',direction='inbound',body='请回答以下问题，附简历',occurred_at=stamp(AT-50))
        self.store.add_reply(k,message_id='i',direction='inbound',body='邀请你参加面试',occurred_at=stamp(AT-40))
        self.store.add_reply(k,message_id='synthetic',direction='inbound',body='请发简历',id_origin='application_status',occurred_at=stamp(AT))
        f=funnel(self.store,self.config,AT)
        self.assertEqual(f['applied'],1); self.assertEqual(f['replies'],{'interview':1,'question':1})
        self.assertEqual(f['interviews'],1); self.assertEqual(f['seven_day_reply_rate'],1)
        r=run_check(self.store,self.config,self.home,AT)
        self.assertIn('funnel',r); self.assertIn('ops_check',r['run_id'])
        self.assertEqual(self.store.latest_run('ops_check')['run_id'],r['run_id'])
        self.assertIn('近7天回复率',render(r))
        self.assertNotIn('funnel',run_check(self.store,self.config,self.home,AT-3600,push=False))

    def test_schedule_times_slots_retry_and_lock(self):
        c=Controller(self.store,self.config,self.home,github=Mock())
        poll(self.store,self.config,self.home,AT,controller=c)
        count=len(self.store.notifications())
        poll(self.store,self.config,self.home,AT+1,controller=c)
        self.assertEqual(count,len(self.store.notifications()))
        self.assertEqual(len(state(self.store)['slots']),4)
        with lock(self.home) as acquired:
            self.assertTrue(acquired)
            with lock(self.home) as second: self.assertFalse(second)
        sent=Mock(return_value={'success':False,'error_code':'transport'})
        drain(self.store,self.config,sender=sent)
        self.assertTrue(all(r['status']=='failed' for r in self.store.notifications()))
        self.store.connection.execute('UPDATE notifications SET next_retry_at=0')
        drain(self.store,self.config,sender=Mock(return_value={'success':True}))
        self.assertTrue(all(r['status']=='sent' for r in self.store.notifications()))
        self.config.ops.enabled=False
        gh=Mock(); c=Controller(self.store,self.config,self.home,github=gh)
        self.assertEqual(poll(self.store,self.config,self.home,AT,controller=c)['status'],'disabled')
        gh.assert_not_called()

    def test_protected_paths_ci_review_and_head_gate(self):
        p=pr_fixture(); e=evidence_fixture(); o=self.config.ops
        self.assertEqual(merge_gate(p,e,o),(True,'ready'))
        for path in ['scripts/deploy.py','scripts/ci-checks.py','scripts/ci-package-smoke.py','.github/workflows/a.yml','mcp/job_agent/store/database.py',
                     'mcp/job_agent/service/safety.py','mcp/job_agent/ops/controller.py','../escape',
                     'mcp/job_agent/browser/ego.py','mcp/job_agent/engine/rate.py']:
            self.assertTrue(protected(path,o.protected_paths),path)
        f,*tail=e
        for path in ['scripts/deploy.py','.github/a']:
            self.assertEqual(merge_gate(p,([{**f[0],'filename':path}],*tail),o)[1],'protected_path')
        self.assertEqual(merge_gate(p,([{**f[0],'previous_filename':'scripts/deploy.py'}],*tail),o)[1],'protected_path')
        for mutate,reason in [({'draft':True},'untrusted_or_stale_pr'),({'additions':301},'change_size'),
                              ({'labels':[]},'untrusted_or_stale_pr'),({'changed_files':2},'incomplete_files')]:
            self.assertEqual(merge_gate({**p,**mutate},e,o)[1],reason)
        self.assertEqual(merge_gate(p,(e[0],[],*e[2:]),o)[1],'missing_ci')
        self.assertEqual(merge_gate(p,(e[0],[{**e[1][0],'conclusion':'skipped'}],*e[2:]),o)[1],'ci_not_green')
        self.assertEqual(merge_gate(p,(e[0],e[1],[],*e[3:]),o)[1],'missing_model_review')
        bad=[dict(priority=2,path=f[0]['filename'],line=1,title='test',detail='test')]
        self.assertEqual(merge_gate(p,evidence_fixture(bad),o)[1],'blocking_model_review')
        self.assertEqual(merge_gate(p,(*e[:2],[{**e[2][0],'user':{'login':'attacker','type':'User'}}],*e[3:]),o)[1],'missing_model_review')
        self.assertFalse(merge_gate(p,(*e[:-1],'z'*40),o)[0])

    def test_queue_limits_next_day_and_persisted_stop_after_two(self):
        self.config.ops.auto_fix=True
        gh=Mock(); gh.issues.return_value=[]; gh.prs.return_value=[]
        issue_numbers=iter(range(1,8))
        gh.api.return_value={'id':18}
        gh.create_issue.side_effect=lambda finding, _run: issue_fixture(next(issue_numbers),finding['fingerprint'])
        fixer=Mock(return_value=123)
        c=Controller(self.store,self.config,self.home,github=gh,fixer=fixer)
        report={'run_id':'r','problems':[problem(p,'receipt_unknown','mcp/job_agent/service/daily.py') for p in ('boss','zhilian','51job','nowcoder')]}
        c.tick(AT,report); self.assertEqual(fixer.call_count,1)
        for _ in range(2):
            active=next(i for i in c.data['items'].values() if i['phase']=='fixing')
            c.fail(active,AT,'test')
            c.start_queue(AT)
        self.assertEqual(fixer.call_count,3)
        active=next(i for i in c.data['items'].values() if i['phase']=='fixing')
        c.fail(active,AT,'test')
        c.start_queue(AT); self.assertEqual(fixer.call_count,3)
        self.assertTrue(any(i.get('owner')=='codex-deep' for i in c.data['items'].values()))
        c.start_queue(AT+86400); self.assertEqual(fixer.call_count,4)
        again=Controller(self.store,self.config,self.home,github=gh)
        self.assertTrue(any(i.get('owner')=='codex-deep' for i in again.data['items'].values()))
        self.assertFalse(self.store.notifications())

    def test_paused_verification_only_yields_to_independent_platforms(self):
        gh=Mock()
        gh.api.return_value={'id':18}
        fixer=Mock(return_value=123)
        self.config.ops.fixer.max_concurrent=1
        self.config.ops.fixer.max_daily=1
        c=Controller(self.store,self.config,self.home,github=gh,fixer=fixer)
        findings=[problem(platform,reason,'mcp/job_agent/service/daily.py') for platform,reason in (
            ('zhilian','precheck_error'),('zhilian','page_structure'),('all','page_structure'),
            ('boss','page_structure'),('nowcoder','page_structure'))]
        gh.issues.return_value=[issue_fixture(number,f['fingerprint'])
                                for number,f in enumerate(findings,1)]
        c.discover({'run_id':'fixture','problems':findings},AT)
        for number,f in enumerate(findings,1):
            c.data['items'][f['fingerprint']]['issue']=number
        c.assign_issues(create=False)
        blocked,same,shared,independent,later=[c.data['items'][f['fingerprint']] for f in findings]
        blocked.update(phase='verifying',deployed_at=AT-600,verify_at=AT+1)
        c.start_queue(AT)
        fixer.assert_not_called()  # Active verification still holds the slot.
        self.store.pause_platform('zhilian','ops_deep_suspended')
        c.start_queue(AT)
        fixer.assert_not_called()  # The original observation period is protected.
        blocked['uncertain_workers']=[{'task':'unconfirmed-worker'}]
        c.start_queue(AT+1)
        fixer.assert_not_called()
        blocked.pop('uncertain_workers')
        c.verify(AT+1)
        c.start_queue(AT+1)
        fixer.assert_called_once()
        self.assertEqual(blocked['phase'],'verifying')
        self.assertEqual((same['phase'],shared['phase']),('queued','queued'))
        self.assertEqual((independent['phase'],later['phase']),('fixing','queued'))
        self.config.ops.fixer.max_daily=2
        c.start_queue(AT+2)
        fixer.assert_called_once()  # A real worker still fills the slot.
        self.config.ops.fixer.max_daily=1
        c.fail(independent,AT+2,'test')
        c.start_queue(AT+2)
        fixer.assert_called_once()  # Yielding the slot did not restore the daily budget.

    def test_deep_worker_can_yield_past_paused_verification_but_not_an_active_deploy(self):
        gh=Mock()
        gh.api.return_value={'id':18}
        fixer=Mock(return_value=123)
        self.config.ops.deep_fixer.max_concurrent=1
        c=Controller(self.store,self.config,self.home,github=gh,fixer=fixer)
        findings=[problem(platform,'page_structure','mcp/job_agent/service/daily.py')
                  for platform in ('zhilian','boss')]
        gh.issues.return_value=[issue_fixture(number,f['fingerprint'])
                                for number,f in enumerate(findings,1)]
        c.discover({'run_id':'fixture','problems':findings},AT)
        old,new=[c.data['items'][f['fingerprint']] for f in findings]
        old.update(phase='deploying',issue=1,deployed_at=AT-600,verify_at=AT)
        new.update(owner='codex-deep',issue=2)
        c.assign_issues(create=False)
        self.store.pause_platform('zhilian','ops_deep_suspended')
        c.start_queue(AT,deep=True)
        fixer.assert_not_called()
        old['phase']='verifying'
        c.start_queue(AT,deep=True)
        fixer.assert_called_once()
        self.assertEqual((old['phase'],new['phase']),('verifying','fixing'))

    def test_issue_dedup_and_ambiguous_create_held(self):
        gh=Mock(); gh.prs.return_value=[]; gh.api.return_value={'id':18}
        f=problem('boss','receipt_unknown','mcp/job_agent/service/daily.py')
        gh.issues.return_value=[issue_fixture(8,f['fingerprint'],actor_id=19),issue_fixture(9,f['fingerprint'])]
        c=Controller(self.store,self.config,self.home,github=gh)
        c.discover({'run_id':'r','problems':[f]},AT); c.assign_issues(); c.assign_issues()
        gh.create_issue.assert_not_called()
        self.assertEqual(next(iter(c.data['items'].values()))['issue'],9)
        self.assertEqual(next(iter(c.data['items'].values()))['issue_repository'],'owner/repo')
        c.assign_issues(); gh.create_issue.assert_not_called()
        next(iter(c.data['items'].values())).pop('issue')
        gh.issues.return_value=[]; gh.create_issue.side_effect=GitHubRemoteError
        c.assign_issues()  # The uncertain create is isolated, never replayed.
        c.assign_issues()
        self.assertEqual(next(iter(c.data['items'].values()))['phase'],'held')
        self.assertEqual(gh.create_issue.call_count,1)

    def test_issue_binding_isolates_missing_mismatched_and_cross_repository_numbers(self):
        gh=Mock()
        gh.api.return_value={'id':18}
        gh.prs.return_value=[pr_fixture()]
        c=Controller(self.store,self.config,self.home,github=gh,fixer=Mock(return_value=123))
        findings=[problem(platform,'receipt_unknown','mcp/job_agent/service/daily.py')
                  for platform in ('boss','zhilian','51job','nowcoder')]
        c.discover({'run_id':'r','problems':findings},AT)
        missing,mismatched,cross_repository,verified=[
            c.data['items'][f['fingerprint']] for f in findings]
        missing.update(issue=167,phase='resolved')
        mismatched.update(issue=8,phase='awaiting_pr',reopen_issue=True,updated_at=AT-7200)
        cross_repository.update(issue=9,phase='queued',issue_repository='owner/legacy')
        verified.update(issue=10,phase='resolved')
        gh.issues.return_value=[
            issue_fixture(8,'a'*24),
            issue_fixture(8,findings[1]['fingerprint'],'owner/legacy'),
            issue_fixture(9,findings[2]['fingerprint']),
            issue_fixture(10,findings[3]['fingerprint']),
        ]
        c.assign_issues(create=False)
        c.poll_prs(AT)
        c.start_queue(AT)
        gh.close_issue.assert_called_once_with(10)
        self.config.ops.repository='Owner/Repo'
        self.assertTrue(c.issue_verified(findings[3]['fingerprint'],verified))
        gh.incident_labels.assert_called_once_with(10,'auto-ops',known_labels=gh.issues.return_value[-1].get('labels'))
        gh.reopen_issue.assert_not_called()
        gh.create_issue.assert_not_called()
        gh.pr.assert_not_called()
        c.fixer.assert_not_called()
        self.assertEqual((missing['issue'],missing['phase']),(167,'resolved'))
        self.assertEqual(missing['issue_binding_error'],'issue_identity_unverified')
        self.assertTrue(mismatched['reopen_issue'])
        self.assertEqual(cross_repository['issue_binding_error'],'repository_mismatch')
        self.assertEqual(verified['issue_repository'],'owner/repo')
        saved=state(self.store)['items']
        self.assertEqual(saved[findings[0]['fingerprint']]['issue'],167)
        self.assertEqual(saved[findings[2]['fingerprint']]['issue_repository'],'owner/legacy')

    def test_local_pr_never_uses_legacy_or_foreign_receipt_for_same_number(self):
        gh=Mock()
        c=Controller(self.store,self.config,self.home,github=gh,local_checks=Mock())
        self.config.ops.review_login='owner'
        for repository in (None,'owner/legacy'):
            with self.subTest(repository=repository):
                receipt={'phase':'repairing','head':SHA,'base':BASE,'task':'pending-worker',
                         'repository':repository}
                c.data['local_prs']={'17':receipt}
                c.poll_local([pr_fixture()],AT)
                self.assertEqual(c.local_receipt(17),{})
                self.assertTrue(receipt['repository_unverified'])
                self.assertEqual(receipt['phase'],'repairing')
                self.assertEqual(receipt['task'],'pending-worker')
        gh.pr.assert_not_called()
        self.assertEqual(c.local_checks.mock_calls,[])

    def test_legacy_local_pr_receipt_migrates_only_with_original_task_provenance(self):
        from job_agent.store import ops as journal

        c=Controller(self.store,self.config,self.home,github=Mock())
        task=self.home/'ops'/'tasks'/'pr-17'/(SHA+'-'+BASE)/'pr-17-repair-2'
        task.mkdir(parents=True)
        number=17
        (task/'task.md').write_text(f'Fix local CI for OWNER/RePo PR #{number}, head {SHA}, branch repair. ')
        receipt=dict(phase='repairing',rounds=2,task=str(task),head=SHA,base=BASE,started_at=AT)
        c.data['local_prs']={'17':receipt}
        c.recover_local_receipts()
        self.assertIs(c.local_receipt(17),receipt)
        self.assertEqual((receipt['rounds'],c.local_active()),(2,1))

        c.data['local_prs']['17']=dict(receipt,repository='owner/old')
        c.recover_local_receipts()
        self.assertEqual(c.local_receipt(17),{})
        self.assertEqual(c.local_active(),1)
        journal.save_result(self.store,journal.task_id(task),{'finished_at':AT+1,'exit_code':0})
        c.recover_local_receipts()
        self.assertEqual(c.local_active(),0)
        self.assertEqual(c.data['local_pr_history']['17'][0]['finished_at'],AT+1)
        self.assertNotIn('17',c.data['local_prs'])

    def test_legacy_inactive_receipts_run_fresh_and_uncertain_workers_need_explicit_release(self):
        c=Controller(self.store,self.config,self.home,github=Mock())
        c.data['local_prs']={'17':dict(phase='ready',rounds=0,head=SHA,base=BASE,ci=True),
                            '18':dict(phase='reserved',head=SHA,base=BASE,ci=True)}
        c.recover_local_receipts()
        self.assertNotIn('17',c.data['local_prs'])
        self.assertEqual(c.data['local_pr_history']['17'][0]['release_reason'],'independent_checks_required')
        self.assertTrue(c.data['local_prs']['18']['repository_unverified'])
        self.assertEqual(c.local_active(),1)
        with self.assertRaises(ValueError):
            c.release_local_receipt(18,BASE)
        c.release_local_receipt(18,SHA)
        self.assertEqual(c.local_active(),0)
        self.assertEqual(c.data['local_pr_history']['18'][0]['release_reason'],'operator_verified_worker_stopped')

    def test_verification_uses_postdeploy_window_and_needs_new_success(self):
        f=problem('boss','receipt_unknown','mcp/job_agent/service/daily.py')
        c=Controller(self.store,self.config,self.home,github=Mock())
        c.discover({'run_id':'r','problems':[f]},AT)
        item=c.data['items'][f['fingerprint']]
        item.update(phase='verifying',issue=9,deployed_at=AT-1000,verify_at=AT-400,attempts=1)
        jid=self.job()
        self.store.record_delivery(jid,status='unverified',reason_code='receipt_unknown',created_at=stamp(AT-2000))
        c.verify(AT); self.assertEqual(item['phase'],'verifying')
        self.store.record_delivery(jid,status='sent',created_at=stamp(AT-20))
        c.verify(AT); self.assertEqual(item['phase'],'resolved')
        # A single new occurrence, below daily frequency threshold, fails verification.
        item.update(phase='verifying',verify_at=AT-1)
        self.store.record_delivery(jid,status='unverified',reason_code='receipt_unknown',created_at=stamp(AT-10))
        c.verify(AT); self.assertEqual(item['failed_repairs'],1)
        item.update(phase='verifying',verify_at=AT-1)
        c.verify(AT); self.assertEqual(item['owner'],'codex-deep')

    def test_deploy_main_command_and_clean_checkout_preconditions(self):
        calls=[]
        def run(cmd,**kw):
            calls.append((cmd,kw))
            output={'branch':'main','status':'','remote':'https://github.com/OWNER/RePo.git','rev-parse':MERGE}
            text=output.get(cmd[1],'') if cmd[0]=='git' else json.dumps({'status':'deployed','commit':MERGE,'health':{'ok':True}})
            return subprocess.CompletedProcess(cmd,0,text,'')
        result=deploy_main(self.config,MERGE,runner=run)
        self.assertEqual(result['commit'],MERGE)
        cmd,kw=calls[-1]
        self.assertEqual(cmd[-2:],['--health-timeout','900']); self.assertIn('/opt/homebrew/bin',kw['env']['PATH'])
        self.assertEqual(kw['cwd'],ROOT)
        def busy(cmd, **kw):
            if cmd[0] == 'git':
                return run(cmd, **kw)
            raise subprocess.CalledProcessError(os.EX_TEMPFAIL, cmd,
                output=json.dumps({'status':'deferred', 'reason':'daily_busy'}))
        self.assertEqual(deploy_main(self.config, MERGE, runner=busy)['reason'], 'daily_busy')
        def dirty(cmd,**kw): return subprocess.CompletedProcess(cmd,0,'dirty' if cmd[1]=='status' else 'main','')
        with self.assertRaises(ValueError): deploy_main(self.config,MERGE,runner=dirty)

    def test_installer_dry_run_and_config_validation(self):
        spec=importlib.util.spec_from_file_location('ops_install',ROOT/'scripts/install-ops.py')
        module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        data=module.make_plist(self.home,self.config)
        self.assertEqual(data['Label'],self.config.deploy.label_prefix+'.job-agent-ops')
        self.assertEqual(len(data['StartCalendarInterval']),4)
        self.assertEqual(data['StartInterval'],300)
        self.assertEqual(data['StandardOutPath'],os.devnull)
        self.assertEqual(data['StandardErrorPath'],os.devnull)
        with self.assertRaises(ValueError): Settings(ops={'check_times':['25:99']})
        with self.assertRaises(ValueError): Settings(ops={'auto_fix':True})
        with self.assertRaises(ValueError): Settings(ops={'rules':{'expected':['x'],'actionable':['x']}})
        with patch('sys.argv',['install-ops.py','--dry-run','--home',str(self.home)]),patch.object(module.subprocess,'run') as launchctl,patch('builtins.print'):
            self.assertEqual(module.main(),0); launchctl.assert_not_called()

    def test_ai_role_filter_recommendation_and_scoring_prompt(self):
        text=(ROOT/'mcp/job_agent/prompts/scoring.md').read_text()
        for word in ['Android','机床','医疗器械','讲师','测试','0-39']:
            self.assertIn(word,text)
        # Existing title filter is reused; changing production defaults is an owner action.
        self.enabled()
        self.config.engine.title_exclude=['Android','机床','医疗器械算法','讲师','培训','测试']
        for title in self.config.engine.title_exclude:
            self.store.upsert_job(platform='boss',platform_job_id=title,url='https://example.invalid/job',company=title,title=title+'工程师')
        jid=self.job(key='target')
        excluded={}
        rows=self.store.daily_candidates(self.config.engine,cutoff=0,clock=AT,max_per_platform=100,planning_exclusions=excluded)
        self.assertEqual([r['id'] for r in rows],[jid])
        self.assertEqual(excluded['boss']['title_excluded'],6)

    def test_full_loop_fake_gh_detached_fixer_and_transactional_deploy(self):
        # A real executable substitute is first in PATH: never touches GitHub.
        bindir=self.home/'bin'; bindir.mkdir()
        ghstate=self.home/'gh-state.json'
        fixture=evidence_fixture(); fixture[0].append({'filename':'mcp/tests/test_example.py','additions':1,'deletions':0,'status':'added'})
        fixture[0][0]['filename']='mcp/job_agent/service/example.py'
        pr=pr_fixture(); pr.update(additions=2,changed_files=2)
        ghstate.write_text(json.dumps({'issues':[],'merged':False,'pr':pr,'evidence':fixture}))
        gh=bindir/'gh'
        gh.write_text('#!'+sys.executable+'\n'+r'''
import json, os, sys
from pathlib import Path
path=Path(os.environ['OPS_FAKE_GH_STATE']); data=json.loads(path.read_text())
args=sys.argv[1:]; endpoint=args[1].split('owner/repo/')[-1]
method=args[args.index('--method')+1] if '--method' in args else 'GET'
request=json.loads(sys.stdin.read()) if '--input' in args else None
p=data['pr']; e=data['evidence']
if endpoint=='user': out={'login':'local-owner','id':18}
elif endpoint.startswith('statuses/'):
    e[4]['statuses']=[{**request,'id':1,'creator':{'login':'local-owner'}}]; out={}
elif '/comments' in endpoint and method=='POST':
    e[2].append({**request,'user':{'login':'local-owner','type':'User'}}); out={}
elif endpoint.startswith('labels?'):
    out=[{'name':name} for name in ('auto-ops','needs-deep','needs-user')]
elif endpoint.startswith('issues?'):
    out=data['issues']
elif endpoint=='issues' and method=='POST':
    assert 'SECRET' not in request['body'] and 'PRIVATE' not in request['body']
    out={'number':9,'body':request['body'],'repository_url':'https://api.github.com/repos/owner/repo','user':{'id':18}}
    data['issues'].append(out)
elif endpoint.startswith('pulls?'): out=[p] if data.get('show_pr') else []
elif endpoint=='pulls/17': out={**p,'merged':data['merged'],'merge_commit_sha':'c'*40}
elif endpoint.startswith('pulls/17/files'): out=e[0]
elif '/check-runs' in endpoint: out={'total_count':len(e[1]),'check_runs':e[1]}
elif '/comments' in endpoint: out=e[2]
elif '/reviews' in endpoint: out=e[3]
elif endpoint.endswith('/status'):  # like GitHub: the combined status omits creator
    out={**e[4],'statuses':[{k:v for k,v in x.items() if k!='creator'} for x in e[4]['statuses']]}
elif '/statuses?' in endpoint: out=e[4]['statuses']
elif endpoint=='git/ref/heads/main': out={'object':{'sha':e[5]}}
elif endpoint=='pulls/17/merge':
    assert request['sha']=='a'*40
    data['merged']=True; out={'merged':True,'sha':'c'*40}
else: raise RuntimeError(endpoint)
path.write_text(json.dumps(data))
print(json.dumps([out] if '--slurp' in args else out))
''')
        gh.chmod(0o700)
        env=patch.dict(os.environ,PATH=str(bindir)+os.pathsep+os.environ['PATH'],OPS_FAKE_GH_STATE=str(ghstate))
        env.start(); self.addCleanup(env.stop)
        fake=self.home/'fixer.py'
        fake.write_text('import pathlib,sys\nprint("PRIVATE SECRET https://example.invalid/full")\nassert sys.stdin.read()==""\nassert "Closes " + chr(35) + str(9) in sys.argv[1]\n')
        self.config.ops.auto_fix=True; self.config.ops.auto_merge=True
        self.config.ops.fixer.command=[sys.executable,str(fake)]
        # Real transactional deploy.py flow with only build/migration/launchd substituted.
        import test_deploy
        app=test_deploy.deploy.Deployer(ROOT,self.home,self.home/'agents',test_deploy.FakeLaunchd(),health_timeout=900)
        app.launchd.loaded=set()
        (self.home/'agents').mkdir(); (self.home/'config.yaml').write_text('daily:\n  enabled: false\n')
        def build(sha):
            runtime=self.home/'runtime'/sha[:12]; runtime.mkdir(parents=True)
            import shutil
            shutil.copytree(ROOT/'examples',runtime/'examples')
            (runtime/'deployment.json').write_text(json.dumps({'commit':sha,'schema_version':7}))
            return runtime
        def deployer(config,sha):
            with patch.object(app,'resolve',return_value=sha),patch.object(app,'build',side_effect=build),\
                 patch.object(app,'smoke',return_value={'hour':8,'minute':0}),patch.object(app,'migrate'):
                return app.deploy(sha)
        clock=time.time()
        # Fake log supplies real parsed diagnostic evidence; no HR text survives extraction.
        logs=self.home/'logs'; logs.mkdir()
        log={'time':stamp(clock-1),'platform':'boss','reason_code':'page_structure',
             'location':'mcp/job_agent/service/example.py','body':'PRIVATE','url':'https://private.invalid/SECRET'}
        (logs/'monitor.log').write_text('\n'.join(json.dumps(log) for _ in range(3)))
        report=collect(self.store,self.config,self.home,clock,free_mb=9999)
        f=next(p for p in report['problems'] if p['reason_code']=='page_structure')
        report={'run_id':'e2e','problems':[f]}
        from job_agent.ops.local import LocalChecks, run
        self.config.ops.gate.mode='local'
        reviewer=self.home/'reviewer.py'
        reviewer.write_text('import sys\nassert sys.stdin.read()==""\nassert "UNTRUSTED GIT DIFF" in sys.argv[1]\nprint(dict(findings=[]).__repr__().replace(chr(39),chr(34)))\n')
        for entry in self.config.ops.reviewers:
            entry.command=[sys.executable,str(reviewer)]
        local=LocalChecks(GitHub('owner/repo'),self.config.ops)
        def local_run(command,**kw):
            if command[0]=='git':
                if 'merge-base' in command: return BASE
                if '--name-only' in command: return 'mcp/job_agent/service/example.py\0'
                if 'diff' in command: return 'diff --git a/mcp/job_agent/service/example.py b/mcp/job_agent/service/example.py\n+pass'
                if 'add' in command: Path(command[-2]).mkdir()
                return ''
            if 'ci-checks.py' in command[-1]:
                self.assertEqual(kw['env']['JOB_AGENT_TESTING'],'1')
                self.assertNotEqual(kw['env']['JOB_AGENT_HOME'],str(self.home))
                kw['log'].write('offline CI substitute passed\n')
                return ''
            return run(command,**kw)
        local.run=local_run
        c=Controller(self.store,self.config,self.home,github=GitHub('owner/repo'),deployer=deployer,local_checks=local)
        c.tick(clock,report)
        item=c.data['items'][f['fingerprint']]
        task=Path(item['task'])
        self.assertIn(str(task),(task/'task.md').read_text())
        # Bound this local subprocess wait to 10 seconds; it never sleeps on external work.
        deadline=time.monotonic()+10
        from job_agent.store import ops as journal
        while not journal.result(self.store,task) and time.monotonic()<deadline: time.sleep(.02)
        self.assertEqual(journal.result(self.store,task)['exit_code'],0)
        from job_agent.ops.controller import _CHILDREN
        for child in _CHILDREN: child.wait(timeout=5)
        self.assertNotIn('PRIVATE',(task/'fixer.log').read_text())
        self.assertNotIn('SECRET',(task/'fixer.log').read_text())
        c.reconcile_fixers(clock+1); self.assertEqual(item['phase'],'awaiting_pr')
        data=json.loads(ghstate.read_text()); data['show_pr']=True; ghstate.write_text(json.dumps(data))
        c.poll_prs(clock+2)
        self.assertEqual(item['phase'],'verifying')
        self.assertTrue(json.loads(ghstate.read_text())['merged'])
        self.assertEqual((self.home/'runtime/current').resolve().name,MERGE[:12])
        self.assertEqual(deployment_health(self.home),'healthy')
        self.store.save_run('monitor',{'platforms':{'boss':{'count':0,'last_success_at':clock+500}}})
        c.verify(item['verify_at']+1)
        self.assertEqual(item['phase'],'resolved')
        self.assertEqual(len(json.loads(ghstate.read_text())['issues']),1)
        self.assertEqual(self.store.schema_version,7)

    def test_busy_deployment_resumes_after_restart_without_remerging_or_breaker(self):
        gh = Mock()
        gh.prs.return_value = []
        gh.api.return_value = {'id': 18}
        gh.api.side_effect=lambda e,**kw: {'id':18} if e=='/user' else {'object':{'sha':MERGE}}
        busy = {'status':'deferred', 'reason':'daily_busy'}
        deployer = Mock(side_effect=[busy, busy, {'status':'deployed'}])
        controller = Controller(self.store, self.config, self.home, github=gh, deployer=deployer)
        finding = problem('boss', 'receipt_unknown', 'mcp/job_agent/service/daily.py')
        fp = finding['fingerprint']
        controller.discover({'run_id':'r', 'problems':[finding]}, AT)
        gh.issues.return_value = [issue_fixture(9, fp)]
        controller.assign_issues(create=True)
        item = controller.data['items'][fp]
        item.update(phase='merging', pr=17)
        controller.perform_deploy(item, MERGE, AT)
        self.assertEqual((item['phase'], item['merge_sha']), ('awaiting_deploy', MERGE))

        restarted = Controller(self.store, self.config, self.home, github=gh, deployer=deployer)
        restarted.assign_issues(create=False)
        with patch.object(restarted, 'local_active', return_value=1):
            restarted.poll_prs(AT+150)
        self.assertEqual(deployer.call_count, 1)
        restarted.poll_prs(AT+300)
        self.assertEqual(restarted.data['items'][fp]['phase'], 'awaiting_deploy')
        restarted.poll_prs(AT+600)
        self.assertEqual(restarted.data['items'][fp]['phase'], 'verifying')
        self.assertEqual([call.args[1] for call in deployer.call_args_list], [MERGE]*3)
        self.assertEqual(restarted.data['auto_merges'][MERGE]['merged_at'], AT)
        self.assertNotIn('failure', restarted.data['auto_merges'][MERGE])
        gh.merge.assert_not_called()

    def test_deployment_failure_held_and_does_not_call_second_rollback(self):
        c=Controller(self.store,self.config,self.home,github=Mock(),deployer=Mock(side_effect=RuntimeError))
        f=problem('boss','receipt_unknown','mcp/job_agent/service/daily.py')
        c.discover({'run_id':'r','problems':[f]},AT)
        item=c.data['items'][f['fingerprint']]; item['issue']=9
        c.perform_deploy(item,MERGE,AT)
        self.assertEqual(item['owner'],'codex-deep'); c.deployer.assert_called_once()
        self.assertFalse(self.store.notifications())
        self.assertTrue(any(i['finding']['reason_code']=='deploy_failed' for i in c.data['items'].values()))

    def test_monitor_stale_respects_hours_and_daily_defer(self):
        self.assertNotIn('monitor_stale',self.reasons())  # 21:30 after default close
        self.assertIn('monitor_stale',self.reasons(AT-3600))
        self.config.daily.enabled=True
        self.store.save_run('daily',{'status':'deferred','started_at':AT-10000,'next_resume_at':AT+10000})
        self.assertNotIn('daily_stale',self.reasons())

    def test_notification_watermark_and_historical_recurrence(self):
        self.store.enqueue_notification('new-alert','tg','','',kind='alert')
        self.store.connection.execute('UPDATE notifications SET created_at=?',(stamp(AT),))
        one=run_check(self.store,self.config,self.home,AT,push=False)
        self.assertEqual(len(one['alerts']),1)
        two=run_check(self.store,self.config,self.home,AT+1,push=False)
        self.assertEqual(two['alerts'],[])
        c=Controller(self.store,self.config,self.home,github=Mock())
        f={**problem('boss','receipt_unknown','mcp/job_agent/service/daily.py'),'last_seen':AT-50}
        c.discover({'run_id':'old','problems':[f]},AT)
        item=c.data['items'][f['fingerprint']];item.update(phase='resolved',verified_at=AT)
        c.discover({'run_id':'next','problems':[f]},AT+1)
        self.assertEqual(item['phase'],'resolved')
        c.discover({'run_id':'fresh','problems':[{**f,'last_seen':AT+10}]},AT+11)
        self.assertEqual(item['failed_repairs'],1)

    def test_protected_pr_not_merged_and_crash_recovery_reserves_worker(self):
        self.config.ops.auto_merge=True
        gh=Mock();gh.prs.return_value=[pr_fixture()];gh.pr.return_value=pr_fixture()
        e=evidence_fixture();e[0][0]['filename']='scripts/deploy.py';gh.evidence.return_value=e
        c=Controller(self.store,self.config,self.home,github=gh)
        f=problem('boss','receipt_unknown','mcp/job_agent/service/daily.py')
        c.discover({'run_id':'r','problems':[f]},AT)
        item=c.data['items'][f['fingerprint']];item.update(phase='awaiting_pr',issue=9,updated_at=AT)
        gh.api.return_value={'id':18}
        gh.issues.return_value=[issue_fixture(9,f['fingerprint'])]
        c.assign_issues(create=False)
        c.poll_prs(AT)
        self.assertEqual(item['owner'],'codex-deep');gh.merge.assert_not_called()
        item.update(phase='starting',task=str(self.home/'9'/'1'),started_at=AT-10000)
        c.reconcile_fixers(AT)
        self.assertEqual(item['owner'],'codex-deep')
        self.assertTrue(item['uncertain_workers'])
        c.start_queue(AT);gh.merge.assert_not_called()

    def test_coverage_verification_needs_delivery_even_after_midnight(self):
        c=Controller(self.store,self.config,self.home,github=Mock())
        f=problem('boss','coverage_gap','mcp/job_agent/service/daily.py')
        c.discover({'run_id':'r','problems':[f]},AT)
        item=c.data['items'][f['fingerprint']]
        item.update(phase='verifying',deployed_at=AT,verify_at=AT+600,issue=9)
        morning=AT+12*3600
        self.store.save_run('monitor',{'platforms':{'boss':{'count':0,'last_success_at':morning}}})
        c.verify(morning)
        self.assertEqual(item['phase'],'verifying')
        jid=self.job();self.store.record_delivery(jid,status='sent',created_at=stamp(morning))
        c.verify(morning+1)
        self.assertEqual(item['phase'],'resolved')
