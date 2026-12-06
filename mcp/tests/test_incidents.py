"""Incident replay and ownership contract, using only temporary homes."""
import json
import unittest
from unittest.mock import Mock
import test_auto_ops as baseline
from test_auto_ops import AT
from job_agent.ops.check import problem
from job_agent.ops.controller import Controller
from job_agent.ops import incidents


class IncidentTests(unittest.TestCase):
    setUp = baseline.OpsTests.setUp

    def control(self):
        gh=Mock(); gh.issues.return_value=[]; gh.prs.return_value=[]; gh.api.return_value={'id':18}
        def create_issue(finding, _run_id):
            issues=gh.issues.return_value
            issue=baseline.issue_fixture(40+len(issues),finding['fingerprint'])
            issues.append(issue)
            return issue
        gh.create_issue.side_effect=create_issue
        return Controller(self.store,self.config,self.home,github=gh,fixer=Mock(return_value=1))

    def test_classes_counts_and_restart(self):
        c=self.control()
        findings=[problem('boss',code,'mcp/job_agent/service/daily.py') for code in
                  ('job_closed','page_structure','login_required','unknown_fault')]
        report=dict(run_id='one',problems=findings)
        c.discover(report,AT); c.discover(report,AT)
        rows=incidents.rows(c.data)
        self.assertEqual(len(rows),4)
        self.assertEqual({r['reason_code']:r['owner'] for r in rows},
                         dict(job_closed='auto-ops',page_structure='auto-ops',login_required='user',unknown_fault='codex-deep'))
        self.assertEqual(len(self.store.notifications()),1)
        c.assign_issues()
        self.assertEqual(c.github.create_issue.call_count,3)
        self.assertEqual(next(r for r in rows if r['reason_code']=='job_closed')['status'],'ignored')
        again=self.control()
        self.assertEqual(len(incidents.rows(again.data)),4)
        self.assertTrue(all(r['count']==1 for r in incidents.rows(again.data)))

    def test_174_four_failures_single_incident_issue_no_tg(self):
        c=self.control()
        for n in range(4):
            c.ops_failure('review','review_failed',AT+n,event_key='174-review-'+str(n),pr=174)
            c.assign_issues()
        row=incidents.rows(c.data)[0]
        self.assertEqual((row['count'],row['owner'],row['status']),(4,'codex-deep','needs_deep'))
        self.assertEqual(row['pr'],174)
        self.assertEqual(c.github.create_issue.call_count,1)
        self.assertEqual(self.store.notifications(),[])

    def test_redaction_and_daily_rotation(self):
        c=self.control()
        f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        f.update(body='private person',url='https://private.invalid/secret',key='secret')
        c.discover(dict(run_id='safe',problems=[f]),AT)
        c.persist()
        text=(self.home/'logs/incidents.jsonl').read_text()
        for unsafe in ('private person','private.invalid','secret'):
            self.assertNotIn(unsafe,text)
        for line in text.splitlines(): self.assertIn('fingerprint',json.loads(line))
        incidents.export(self.store,self.home,AT+86400)
        self.assertTrue(list((self.home/'logs').glob('incidents.*.jsonl')))
        incidents.export(self.store,self.home,AT+31*86400)
        self.assertFalse(list((self.home/'logs').glob('incidents.2026-11-30.jsonl')))

    def test_recurrence_reopens_same_issue_and_escalates_after_two(self):
        c=self.control(); f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT); c.assign_issues()
        item=c.data['items'][f['fingerprint']]
        for n in range(2):
            item.update(phase='resolved',verified_at=AT+n*10)
            c.discover(dict(run_id='again'+str(n),problems=[dict(f,last_seen=AT+n*10+1)]),AT+n*10+2)
            c.assign_issues()
        self.assertEqual(item['owner'],'codex-deep')
        self.assertEqual(item['failed_repairs'],2)
        self.assertEqual(c.github.create_issue.call_count,1)
        self.assertEqual(c.github.reopen_issue.call_count,2)
        self.assertTrue(any(e['owner']=='codex-deep' for e in item['history']))
        self.assertFalse(self.store.notifications())

    def test_deep_budget_command_history_and_two_failures_scope_pause(self):
        c=self.control(); self.config.ops.auto_fix=True
        f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT); c.assign_issues()
        item=c.data['items'][f['fingerprint']]
        c.fail(item,AT,'test'); c.fail(item,AT,'test')
        self.config.ops.deep_fixer.model='configured-deep'
        self.config.ops.deep_fixer.model_arg='env:DEEP_REPAIR_MODEL'
        c.start_queue(AT,deep=True)
        self.assertEqual(c.fixer.call_count,1)
        command=c.fixer.call_args.args[1]
        self.assertIn('model_reasoning_effort="xhigh"',command)
        self.assertEqual(command[:2],['env','DEEP_REPAIR_MODEL=configured-deep'])
        from pathlib import Path
        task=Path(item['task'])
        self.assertIn('stop and rethink',(task/'task.md').read_text())
        self.assertIn(f['fingerprint'],(task/'task.md').read_text())
        c.fail(item,AT+1,'fixer_failed')
        c.start_queue(AT+2,deep=True); self.assertEqual(c.fixer.call_count,1)
        c.start_queue(AT+86400,deep=True); self.assertEqual(c.fixer.call_count,2)
        c.fail(item,AT+86401,'fixer_failed')
        c.assign_issues()
        self.assertEqual(item['owner'],'user')
        self.assertEqual(self.store.paused_platforms(),{'boss':'ops_deep_exhausted'})
        self.assertEqual(len(self.store.notifications()),1)
        c.discover(dict(run_id='repeat',problems=[f]),AT+86402)
        self.assertEqual(len(self.store.notifications()),1)

    def test_collect_expected_and_interrupted_placeholder_below_threshold(self):
        jid=baseline.OpsTests.job(self)
        self.store.record_delivery(jid,status='unverified',reason_code='interrupted',created_at=baseline.stamp(AT-3))
        self.store.record_delivery(jid,status='sent',created_at=baseline.stamp(AT-2))
        other=baseline.OpsTests.job(self,key='closed')
        self.store.record_delivery(other,status='skipped',reason_code='job_closed',created_at=baseline.stamp(AT-1))
        report=baseline.collect(self.store,self.config,self.home,AT,free_mb=9999)
        self.assertNotIn('interrupted',{r['reason_code'] for r in report['incidents']})
        self.assertIn('job_closed',{r['reason_code'] for r in report['incidents']})
        c=self.control(); c.discover(dict(report,run_id='first'),AT)
        counts={r['fingerprint']:r['count'] for r in incidents.rows(c.data)}
        c.discover(dict(report,run_id='second'),AT+1)
        self.assertEqual(counts,{r['fingerprint']:r['count'] for r in incidents.rows(c.data)})

    def test_deep_decision_cannot_change_job_direction(self):
        c=self.control(); f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT)
        item=c.data['items'][f['fingerprint']]; c.escalate(item,AT,'test')
        task=self.home/'decision'; task.mkdir()
        (task/'decision.json').write_text(json.dumps({'action':'configure','changes':{'engine.title_exclude':['new']}}))
        c.deep_decision(item,task,AT)
        self.assertEqual(item['deep_failures'],1)
        (task/'decision.json').write_text(json.dumps({'action':'suspend'}))
        c.deep_decision(item,task,AT+1)
        self.assertEqual(item['phase'],'resolved')
        self.assertEqual(self.store.paused_platforms(),{'boss':'ops_deep_suspended'})

    def test_protected_requires_all_reviews_ci_rehearsal_and_regression(self):
        from job_agent.ops.github import merge_gate
        from job_agent.ops.review import marker, policy_id
        from test_auto_ops import pr_fixture,evidence_fixture,SHA,BASE,ROOT
        o=self.config.ops; o.repo_path=str(ROOT); o.gate.mode='local'; o.review_login='owner'
        o.reviewers[2].enabled=True; o.reviewers[2].command=['offline-gemini']; o.reviewers[2].model='offline-high'
        p=pr_fixture(); p.update(changed_files=2,additions=2)
        e=list(evidence_fixture()); e[0][0]['filename']='mcp/job_agent/ops/example.py'
        e[0].append(dict(filename='mcp/tests/test_example.py',additions=1,deletions=0,status='added'))
        e[4]={'sha':SHA,'statuses':[{'context':'job-agent/local-ci','state':'success','creator':{'login':'owner'}}]}
        e[2]=[dict(body=marker(SHA,BASE,lane,policy_id(o,lane),[]),user={'login':'owner'}) for lane in ('general','security','cross')]
        self.assertEqual(merge_gate(p,e,o),(True,'ready'))
        o.reviewers[2].required=False
        self.assertEqual(merge_gate(p,e,o),(False,'protected_path'))
        o.reviewers[2].required=True
        e[4]['statuses'][0]['id']=2
        e[4]['statuses'].append({'id':1,'context':'job-agent/local-ci','state':'pending','creator':{'login':'owner'}})
        self.assertEqual(merge_gate(p,e,o),(True,'ready'))
        e[4]['statuses'].append({'id':3,'context':'optional','state':'failure'})
        self.assertEqual(merge_gate(p,e,o)[1],'ci_not_green')
        e[4]['statuses'].pop()
        e[1]=[]; self.assertEqual(merge_gate(p,e,o)[1],'missing_ci')
        e[1]=evidence_fixture()[1]
        for lane in ('general','security','cross'):
            saved=e[2]; e[2]=[comment for comment in saved if comment['body']!=marker(SHA,BASE,lane,policy_id(o,lane),[])]
            self.assertFalse(merge_gate(p,e,o)[0]); e[2]=saved
        e[0][1]['additions']=0
        p['additions']=1
        self.assertEqual(merge_gate(p,e,o)[1],'missing_regression_test')

    def test_one_hour_gate_wait_creates_deep_incident_once(self):
        from test_auto_ops import pr_fixture,evidence_fixture
        c=self.control(); self.config.ops.gate.mode='github'
        f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT)
        item=c.data['items'][f['fingerprint']]; item.update(phase='awaiting_pr',issue=9,updated_at=AT)
        c.github.issues.return_value.append(baseline.issue_fixture(9,f['fingerprint']))
        c.assign_issues(create=False)
        pr=pr_fixture(); e=list(evidence_fixture()); e[1][0]['conclusion']='failure'
        c.github.prs.return_value=[pr]; c.github.pr.return_value=pr; c.github.evidence.return_value=e
        c.poll_prs(AT); self.assertEqual(len(incidents.rows(c.data)),1)
        c.poll_prs(AT+3601); c.poll_prs(AT+3602)
        faults=[r for r in incidents.rows(c.data) if r['reason_code']=='ci_not_green']
        self.assertEqual(len(faults),1); self.assertEqual(faults[0]['owner'],'codex-deep')
        self.assertEqual(faults[0]['count'],1)
        self.assertFalse(self.store.notifications())

    def test_cli_filters_and_evening_summary(self):
        from argparse import ArgumentParser
        from job_agent.ops.cli import add_parser
        parser=ArgumentParser(); add_parser(parser.add_subparsers())
        args=parser.parse_args(['ops','incidents','--owner','codex-deep','--open'])
        self.assertEqual((args.owner,args.opened),('codex-deep',True))
        c=self.control(); c.ops_failure('review','review_failed',AT,event_key='one')
        c.discover(dict(run_id='login',problems=[problem('boss','login_required','mcp/job_agent/service/daily.py')]),AT)
        report=baseline.run_check(self.store,self.config,self.home,AT,push=False)
        self.assertIn('待处理问题：Codex 深度 1 个 / 你 1 个',baseline.render(report))
        from job_agent.service.dashboard import ops_summary
        summary=ops_summary(self.store,self.config)
        self.assertEqual({r['owner'] for r in summary['incidents']},{'codex-deep','user'})

    def test_protected_pr_uses_deep_session_before_strict_auto_merge(self):
        from job_agent.ops.review import marker,policy_id
        from job_agent.store import ops as journal
        from pathlib import Path
        from test_auto_ops import pr_fixture,evidence_fixture,SHA,BASE,ROOT
        c=self.control(); o=self.config.ops
        o.repo_path=str(ROOT); o.gate.mode='local'; o.review_login='owner'; o.auto_merge=True; o.deploy=True
        o.reviewers[2].enabled=True; o.reviewers[2].command=['offline-gemini']; o.reviewers[2].model='offline-high'
        p=pr_fixture(); p.update(changed_files=2,additions=2)
        e=list(evidence_fixture()); e[0][0]['filename']='mcp/job_agent/ops/example.py'
        e[0].append(dict(filename='mcp/tests/test_example.py',additions=1,deletions=0,status='added'))
        e[4]={'sha':SHA,'statuses':[{'context':'job-agent/local-ci','state':'success','creator':{'login':'owner'}}]}
        e[2]=[dict(body=marker(SHA,BASE,lane,policy_id(o,lane),[]),user={'login':'owner'}) for lane in ('general','security','cross')]
        c.github.prs.return_value=[p]; c.github.pr.return_value=p; c.github.evidence.return_value=e
        c.github.merge.return_value={'merged':True,'sha':'c'*40}; c.deployer=Mock()
        c.data['local_prs']={'17':dict(phase='ready',rounds=0,repository=o.repository,head=SHA,base=BASE,ci=True,
            review='completed',security_review='completed',cross_review='completed',
            review_policies={lane:SHA+':'+BASE+':'+policy_id(o,lane) for lane in ('general','security','cross')})}
        f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT)
        item=c.data['items'][f['fingerprint']]; item.update(phase='awaiting_pr',issue=9,updated_at=AT)
        c.github.issues.return_value.append(baseline.issue_fixture(9,f['fingerprint']))
        c.assign_issues(create=False)
        c.poll_prs(AT)
        self.assertEqual(item['owner'],'codex-deep'); c.github.merge.assert_not_called()
        c.start_queue(AT,deep=True)
        journal.save_result(self.store,journal.task_id(Path(item['task'])),{'finished_at':AT+1,'exit_code':0})
        c.reconcile_fixers(AT+2); c.poll_prs(AT+3)
        c.github.merge.assert_called_once(); c.deployer.assert_called_once()
        self.assertEqual(item['status'],'verifying')
        self.assertIn('deployed',[e['status'] for e in item['history']])
        self.assertFalse(self.store.notifications())

    def test_unknown_worker_has_one_read_only_deep_investigator(self):
        c=self.control(); self.config.ops.auto_fix=True
        f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT); c.assign_issues(); c.start_queue(AT)
        item=c.data['items'][f['fingerprint']]; old_task=item['task']
        c.reconcile_fixers(AT+3*3600)
        self.assertEqual(item['owner'],'codex-deep')
        self.assertEqual(item['uncertain_workers'][0]['task'],old_task)
        c.start_queue(AT+3*3600,deep=True)
        self.assertEqual(c.fixer.call_count,2)
        from pathlib import Path
        prompt=(Path(item['task'])/'task.md').read_text()
        self.assertIn('read-only investigator',prompt)
        c.start_queue(AT+3*3600+1,deep=True)
        self.assertEqual(c.fixer.call_count,2)
        self.assertFalse(self.store.notifications())

    def test_replay_four_review_attempts_from_controller(self):
        from test_auto_ops import pr_fixture,evidence_fixture,ROOT
        c=self.control(); o=self.config.ops; o.repo_path=str(ROOT); o.review_login='owner'; o.gate.mode='local'
        pr=pr_fixture(); pr['number']=174
        c.github.pr.return_value=pr
        c.github.evidence.return_value=evidence_fixture()
        checks=Mock(); checks.ci.return_value=True
        def review(pr,task,**kwargs):
            if kwargs['reviewer'].lane=='general': raise TimeoutError('sanitized replay')
        checks.review.side_effect=review; c.local_checks=checks
        for n in range(4):
            pr['head']['sha']=str(n+1)*40
            c.poll_local([pr],AT+n)
            c.assign_issues()
        rows=incidents.rows(c.data)
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['owner'],rows[0]['count'],rows[0]['reason_code']),('codex-deep',4,'review_failed'))
        self.assertEqual(c.github.create_issue.call_count,1)
        self.assertEqual(self.store.notifications(),[])

    def test_breaker_only_related_deep_recovery_restores_after_verification(self):
        from unittest.mock import patch
        c=self.control(); o=self.config.ops; o.deploy=True; o.auto_merge=False
        f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT)
        item=c.data['items'][f['fingerprint']]
        item.update(owner='codex-deep',issue=9,pr=17,merge_sha='c'*40)
        c.data['breaker']={'status':'applied','sha':'c'*40}
        self.assertTrue(c.recovery_allowed(item))
        other=dict(item,merge_sha='d'*40)
        self.assertFalse(c.recovery_allowed(other))
        c.record_merge(item,'d'*40,AT)
        self.assertTrue(item['breaker_recovery'])
        self.assertFalse(c.recovery_allowed(item))
        item.update(phase='verifying',deployed_at=AT,verify_at=AT+600)
        self.store.save_run('monitor',{'platforms':{'boss':{'count':0,'last_success_at':AT+601}}})
        with patch('job_agent.service.settings.update_settings',return_value={'history_id':'offline'}) as update:
            c.verify(AT+602)
        update.assert_called_once_with({'ops.auto_merge':True},confirm=True,actor='codex-deep',reason='verified_breaker_recovery',source='ops')
        self.assertEqual(c.data['breaker']['status'],'recovered')
        self.assertTrue(o.auto_merge)
        self.assertEqual(item['phase'],'resolved')

    def test_private_identifiers_are_not_trusted_as_diagnostic_fields(self):
        secret='ghp_'+('x'*32)
        phone='1'+('3'*10)
        f=incidents.safe_finding(dict(platform='PrivatePerson',reason_code=secret,
                                     run_id=phone,location='/private/customer/home.py'))
        text=json.dumps(f)
        for value in ('PrivatePerson',secret,phone,'customer'):
            self.assertNotIn(value,text)
        self.assertEqual(f['platform'],'unknown')
        self.assertEqual(f['location'],'unknown')

    def test_github_skips_label_network_when_listing_already_matches(self):
        from job_agent.ops.github import GitHub
        gh=GitHub('owner/repo'); gh.api=Mock(side_effect=AssertionError('unnecessary label request'))
        gh.incident_labels(40,'codex-deep',known_labels=[
            {'name':'auto-ops'},{'name':'needs-deep'},{'name':'bug'}])
        gh.api.assert_not_called()

    def test_github_changed_labels_refresh_before_preserving_unrelated_labels(self):
        from job_agent.ops.github import GitHub
        gh=GitHub('owner/repo'); gh._labels_ready=True
        gh.api=Mock(side_effect=[[{'name':'auto-ops'},{'name':'needs-deep'},
                                {'name':'concurrently-added'}],{}])
        gh.incident_labels(40,'user',known_labels=[{'name':'auto-ops'},{'name':'needs-deep'}])
        self.assertEqual(gh.api.call_args_list[0].args,('issues/40/labels',))
        self.assertEqual(set(gh.api.call_args_list[1].kwargs['data']['labels']),
                         {'auto-ops','needs-user','concurrently-added'})

    def test_github_provisions_stable_labels_and_preserves_unrelated_labels(self):
        from job_agent.ops.github import GitHub
        gh=GitHub('owner/repo'); gh.api=Mock()
        def api(endpoint,**kwargs):
            if endpoint=='labels?per_page=100': return [{'name':'auto-ops'}]
            if endpoint.endswith('/labels') and kwargs.get('method','GET')=='GET':
                return [{'name':'auto-ops'},{'name':'needs-deep'},{'name':'bug'}]
            if endpoint=='issues': return {'number':40}
            return {}
        gh.api.side_effect=api
        gh.create_issue(dict(problem('boss','page_structure','mcp/job_agent/service/daily.py'),owner='codex-deep'),'safe')
        gh.incident_labels(40,'user')
        creates=[call.kwargs['data']['name'] for call in gh.api.call_args_list if call.args[0]=='labels']
        self.assertEqual(creates,['needs-deep','needs-user'])
        updates=[call.kwargs['data']['labels'] for call in gh.api.call_args_list if call.kwargs.get('method')=='PUT']
        self.assertEqual(set(updates[0]),{'auto-ops','needs-user','bug'})

    def test_deep_legacy_timeout_decision_only_changes_review_timeouts(self):
        from job_agent.config import load_config
        c=self.control()
        (self.home/'config.yaml').write_text('ops:\n  reviewer:\n    command: [offline-review]\n    timeout_minutes: 15\n')
        c.config=load_config()
        f=problem('boss','page_structure','mcp/job_agent/service/daily.py')
        c.discover(dict(run_id='one',problems=[f]),AT)
        item=c.data['items'][f['fingerprint']]; c.escalate(item,AT,'test')
        task=self.home/'decision'; task.mkdir()
        (task/'decision.json').write_text(json.dumps({'action':'configure',
            'changes':{'ops.reviewer.timeout_minutes':22}}))
        c.deep_decision(item,task,AT)
        current=load_config().ops.reviewers
        self.assertEqual([r.timeout_minutes for r in current], [22,22,15])
        self.assertEqual([r.command for r in current[:2]], [['offline-review'],['offline-review']])
        self.assertEqual(item['phase'],'verifying')
