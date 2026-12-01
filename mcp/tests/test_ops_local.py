"""Local gates use only offline GitHub/Codex substitutes and temporary job data."""
import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.ops.controller import Controller
from job_agent.ops.github import GitHub, merge_gate
from job_agent.ops.local import LocalChecks, CONTEXT, run
from job_agent.ops.review import marker, policy_id
from job_agent.store import SQLiteDeliveryStore
from job_agent.store import ops as journal
from test_auto_ops import pr_fixture, evidence_fixture, AT, SHA, BASE, ROOT


def local_evidence(findings=None):
    e=list(copy.deepcopy(evidence_fixture(findings)))
    e[1]=[{'head_sha':'old','conclusion':'failure'}]  # Actions must not affect local mode.
    o=Settings(ops={'repo_path':str(ROOT)}).ops
    e[2]=[{'body':marker(SHA,BASE,lane,policy_id(o,lane),findings or []),
           'user':{'login':'owner','type':'User'}} for lane in ('general','security')]
    e[4]={'sha':SHA,'statuses':[{'id':2,'context':CONTEXT,'state':'success','creator':{'login':'owner'}}]}
    return e


class LocalOpsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.home=Path(self.tmp.name)
        env=patch.dict(os.environ,JOB_AGENT_HOME=str(self.home)); env.start(); self.addCleanup(env.stop)
        self.config=Settings(notify={'enabled':True,'channels':{'tg':{'type':'telegram','enabled':True,'chat_id':'offline'}}},ops={'enabled':True,'repository':'owner/repo','repo_path':str(ROOT),
                                 'reviewer':{'login':'owner'}})
        self.store=SQLiteDeliveryStore(self.home/'jobs.sqlite3',dry_run=False); self.addCleanup(self.store.close)
        self.gh=Mock(); self.gh.api.return_value=[]; self.pr=pr_fixture(); self.pr['head']['ref']='fix/example'
        self.gh.prs.return_value=[self.pr]; self.gh.pr.return_value=self.pr
        self.gh.evidence.return_value=local_evidence()
        self.local=Mock(); self.local.ci.return_value=True
        self.local.prepare_repair.side_effect=lambda pr, task: task/'checkout'
        self.c=Controller(self.store,self.config,self.home,github=self.gh,local_checks=self.local,fixer=Mock(return_value=123))

    def test_safe_defaults_and_modes(self):
        o=Settings().ops
        self.assertEqual(o.gate.mode,'local')
        self.assertFalse(any((o.enabled,o.replies,o.auto_fix,o.auto_merge,o.deploy)))
        self.assertIn('read-only',o.reviewers[0].command)
        for values in ({'gate':{'mode':'unknown'}},{'reviewer':{'command':[]}},{'reviewer':{'timeout_minutes':0}}):
            with self.assertRaises(ValueError): Settings(ops=values)

    def test_local_gate_rejects_missing_old_wrong_actor_failed_pending_and_blocking(self):
        e=local_evidence(); o=self.config.ops
        self.assertEqual(merge_gate(self.pr,e,o),(True,'ready'))
        for mutate,reason in [({'sha':'old'},'stale_local_ci'),({'statuses':[]},'missing_ci'),
                             ({'statuses':[{'context':CONTEXT,'state':'failure','creator':{'login':'owner'}}]},'ci_not_green'),
                             ({'statuses':[{'context':CONTEXT,'state':'pending','creator':{'login':'owner'}}]},'ci_not_green'),
                             ({'statuses':[{'context':CONTEXT,'state':'success','creator':{'login':'attacker'}}]},'ci_not_green')]:
            changed=copy.deepcopy(e); changed[4].update(mutate)
            self.assertEqual(merge_gate(self.pr,changed,o)[1],reason)
        for body in ('invalid', e[2][0]['body'].replace('job-agent-review-result','wrong')):
            changed=copy.deepcopy(e); changed[2][0]['body']=body
            self.assertEqual(merge_gate(self.pr,changed,o)[1],'missing_model_review')
        changed=copy.deepcopy(e);changed[2][0]['user']['login']='attacker'
        self.assertEqual(merge_gate(self.pr,changed,o)[1],'missing_model_review')
        changed=copy.deepcopy(e);changed[-1]='c'*40
        self.assertFalse(merge_gate(self.pr,changed,o)[0])
        changed=copy.deepcopy(e); changed[4]['sha']='d'*40
        pr=copy.deepcopy(self.pr);pr['head']['sha']='d'*40
        self.assertEqual(merge_gate(pr,changed,o)[1],'missing_model_review')
        changed=copy.deepcopy(e);changed[3]=[{'state':'CHANGES_REQUESTED','user':{'login':'maintainer'}}]
        self.assertEqual(merge_gate(self.pr,changed,o)[1],'changes_requested')
        finding=dict(priority=2,path=e[0][0]['filename'],line=1,title='bug',detail='details')
        self.assertEqual(merge_gate(self.pr,local_evidence([finding]),o)[1],'blocking_model_review')
        e[4]['statuses'].append({'id':3,'context':CONTEXT,'state':'failure','creator':{'login':'owner'}})
        self.assertEqual(merge_gate(self.pr,e,o)[1],'ci_not_green')

    def test_poll_once_per_head_base_and_restart(self):
        self.c.poll_prs(AT); self.c.poll_prs(AT+1)
        self.local.ci.assert_called_once(); self.assertEqual(self.local.review.call_count,2)
        again=Controller(self.store,self.config,self.home,github=self.gh,local_checks=self.local)
        again.poll_prs(AT+2); self.assertEqual(self.local.ci.call_count,1)
        self.pr['base']['sha']='c'*40
        self.gh.evidence.return_value[-1]='c'*40
        again.poll_prs(AT+3)
        self.assertEqual(self.local.ci.call_count,1); self.assertEqual(self.local.review.call_count,4)
        self.pr['head']['sha']='d'*40
        again.poll_prs(AT+4); self.assertEqual(self.local.ci.call_count,2)
        self.gh.merge.assert_not_called()

    def test_repository_case_change_preserves_receipt_and_pr_trust(self):
        self.c.poll_prs(AT)
        receipt=self.c.data['local_prs']['17']
        self.config.ops.repository='Owner/Repo'
        self.assertIs(self.c.local_receipt(17),receipt)
        self.c.poll_prs(AT+1)
        self.assertEqual(self.c.current_gate(self.pr),(True,'ready'))
        self.local.ci.assert_called_once()
        self.assertEqual(self.local.review.call_count,2)
        self.assertNotIn('17',self.c.data.get('local_pr_history',{}))

    def test_stale_base_updates_branch_instead_of_waiting(self):
        self.gh.evidence.return_value[-1]='c'*40  # main moved on after the PR was opened
        self.c.poll_prs(AT)
        self.gh.update_branch.assert_called_once_with(self.pr)
        self.local.ci.assert_not_called(); self.gh.merge.assert_not_called()
        self.pr['labels']=[]  # untrusted PRs are never touched
        self.gh.update_branch.reset_mock(); self.c.poll_prs(AT+1)
        self.gh.update_branch.assert_not_called()

    def test_review_timeout_failure_does_not_pass_and_shared_worker_limit(self):
        self.local.review.side_effect=subprocess.TimeoutExpired('codex',1)
        self.c.data['items']['other']={'phase':'fixing'}
        self.c.poll_prs(AT); self.local.ci.assert_not_called()
        self.c.data['items'].clear(); self.c.poll_prs(AT+1)
        receipt=self.c.data['local_prs']['17']
        self.assertEqual(receipt['review'],'failed'); self.gh.merge.assert_not_called()
        self.c.poll_prs(AT+2); self.assertEqual(self.local.review.call_count,2)
        receipt['phase']='reserved'; self.c.persist()
        self.assertEqual(self.c.local_active(),1)
        self.c.poll_prs(AT+3); self.assertEqual(self.local.review.call_count,2)

    def test_existing_pr_ownership_survives_unverified_issue(self):
        self.config.ops.auto_fix=True
        self.local.ci.return_value=False
        current=self.config.ops.repository
        for owner in ('codex-deep','user'):
            with self.subTest(owner=owner):
                self.c.data['items']['incident']={
                    'owner':owner,'phase':'queued','pr':self.pr['number'],
                    'issue':9,'issue_repository':current,'issue_binding_error':'issue_identity_unverified',
                }
                self.c.poll_local([self.pr],AT)
                self.c.fixer.assert_not_called()
                self.local.prepare_repair.assert_not_called()
        self.c.data['items']['incident']['pr_repository']='owner/old'
        self.c.poll_local([self.pr],AT+1)
        self.c.fixer.assert_called_once()

    def test_stale_pr_with_unverified_deep_ownership_is_not_updated(self):
        self.c.data['items']['incident']={
            'owner':'codex-deep','phase':'queued','pr':self.pr['number'],
            'pr_repository':self.config.ops.repository,'issue_binding_error':'issue_identity_unverified',
        }
        self.gh.evidence.return_value[-1]='c'*40
        self.c.poll_local([self.pr],AT)
        self.gh.update_branch.assert_not_called()

    def test_two_repair_rounds_persist_across_heads_and_restart_then_escalate(self):
        self.config.ops.auto_fix=True; self.local.ci.return_value=False
        for i in range(3):
            self.pr['head']['sha']=str(i+1)*40
            self.c.poll_prs(AT+i*100)
            receipt=self.c.data['local_prs']['17']
            if i<2:
                self.assertEqual(receipt['phase'],'repairing')
                self.assertEqual(receipt['rounds'],i+1)
                prompt=(Path(receipt['task'])/'task.md').read_text()
                self.assertIn('branch fix/example',prompt);self.assertIn('temporary JOB_AGENT_HOME',prompt)
                self.assertIn('skills/job-agent-ops/SKILL.md',prompt);self.assertIn('read-only',prompt)
                journal.save_result(self.store,journal.task_id(receipt['task']),{'finished_at':AT+i*100+1,'exit_code':0})
                self.c.poll_prs(AT+i*100+2)
                self.assertEqual(receipt['phase'],'waiting_head')
                fixer=self.c.fixer
                self.c=Controller(self.store,self.config,self.home,github=self.gh,local_checks=self.local,fixer=fixer)
        self.assertEqual(self.c.fixer.call_count,2)
        self.assertEqual(receipt['phase'],'halted')
        self.assertEqual(receipt['rounds'],2)
        self.local.review.assert_not_called()
        self.assertFalse(self.store.notifications())
        self.assertTrue(any(i.get('owner')=='codex-deep' for i in self.c.data['items'].values()))

    def test_repository_round_trip_preserves_repair_budget_and_task_history(self):
        self.config.ops.auto_fix=True
        self.local.ci.return_value=False
        key=str(self.pr['number'])

        self.c.poll_local([self.pr],AT)
        first=Path(self.c.data['local_prs'][key]['task'])
        (first/'prior-evidence').write_text('first attempt')
        journal.save_result(self.store,journal.task_id(first),{'finished_at':AT+1,'exit_code':0})
        self.config.ops.repository='owner/alternate'
        self.c.poll_local([],AT+2)
        self.assertEqual(self.c.data['local_pr_history'][key][-1]['rounds'],1)
        previous=first.parent/f'pr-owner@repo-{key}-repair-2'
        previous.mkdir()
        (previous/'prior-evidence').write_text('previous directory')
        self.assertEqual(self.c.local_repair_rounds(key),0)

        self.config.ops.repository='OWNER/REPO'
        self.c.poll_local([self.pr],AT+3)
        receipt=self.c.data['local_prs'][key]
        second=Path(receipt['task'])
        self.assertEqual(receipt['rounds'],2)
        self.assertNotEqual(first,second)
        self.assertNotEqual(previous,second)
        self.assertEqual((first/'prior-evidence').read_text(),'first attempt')
        self.assertEqual((previous/'prior-evidence').read_text(),'previous directory')
        self.assertEqual(self.c.local_repair_task(key,receipt),second)
        self.assertFalse(journal.result(self.store,second))
        journal.save_result(self.store,journal.task_id(second),{'finished_at':AT+4,'exit_code':0})

        self.config.ops.repository='owner/alternate'
        self.c.poll_local([],AT+5)
        self.config.ops.repository='owner/repo'
        self.c.poll_local([self.pr],AT+6)
        self.assertEqual(self.c.data['local_prs'][key]['rounds'],2)
        self.assertEqual(self.c.data['local_prs'][key]['phase'],'halted')
        self.assertEqual(self.c.fixer.call_count,2)

    def test_two_prs_with_identical_shas_cannot_share_worker_receipts(self):
        self.config.ops.auto_fix=True;self.config.ops.fixer.max_concurrent=2
        self.local.ci.return_value=False
        other=copy.deepcopy(self.pr);other['number']=18;other['head']['ref']='fix/other'
        self.gh.prs.return_value=[self.pr,other]
        self.gh.pr.side_effect=lambda number: self.pr if number==17 else other
        self.c.poll_prs(AT)
        first=Path(self.c.data['local_prs']['17']['task'])
        second=Path(self.c.data['local_prs']['18']['task'])
        self.assertNotEqual(journal.task_id(first),journal.task_id(second))
        journal.save_result(self.store,journal.task_id(first),{'finished_at':AT+1,'exit_code':0})
        self.assertFalse(journal.result(self.store,second))

    def test_ci_infrastructure_failure_is_not_a_code_repair(self):
        self.config.ops.auto_fix=True
        self.local.ci.side_effect=RuntimeError('status service unavailable')
        self.c.poll_prs(AT)
        self.assertEqual(self.c.data['local_prs']['17']['phase'],'halted')
        self.c.fixer.assert_not_called();self.local.review.assert_not_called()

    def test_local_repair_uses_detached_worker_in_prepared_checkout(self):
        import time
        from job_agent.ops.controller import launch_fixer, _CHILDREN
        self.config.ops.auto_fix=True; self.local.ci.return_value=False
        def prepare(pr,task):
            checkout=task/'checkout';checkout.mkdir();(checkout/'isolated').touch()
            return checkout
        self.local.prepare_repair.side_effect=prepare
        fake=self.home/'codex-fixer.py'
        fake.write_text('import pathlib,sys\nassert sys.stdin.read()==""\nassert pathlib.Path("isolated").exists()\nassert "branch fix/example" in sys.argv[1]\n')
        self.config.ops.fixer.command=[sys.executable,str(fake)]
        self.c.fixer=launch_fixer
        self.c.poll_prs(AT)
        task=Path(self.c.data['local_prs']['17']['task'])
        deadline=time.monotonic()+10
        while not journal.result(self.store,task) and time.monotonic()<deadline: time.sleep(.01)
        self.assertEqual(journal.result(self.store,task)['exit_code'],0)
        for child in _CHILDREN: child.wait(timeout=5)
        self.c.poll_prs(AT+2)
        self.assertEqual(self.c.data['local_prs']['17']['phase'],'waiting_head')

    def test_daily_budget_and_untrusted_pr_never_execute(self):
        self.config.ops.auto_fix=True;self.config.ops.fixer.max_daily=1
        self.local.ci.return_value=False
        self.store.append_event({'at':AT},source_key='ops-attempt:earlier')
        self.c.poll_prs(AT);self.c.fixer.assert_not_called()
        self.c.poll_prs(AT+86400);self.c.fixer.assert_called_once()
        self.local.reset_mock();self.pr['head']['repo']['full_name']='fork/repo'
        self.c.poll_prs(AT+86401);self.local.ci.assert_not_called()

    def test_real_git_checkout_exact_head_cleanup_and_isolated_ci_environment(self):
        origin=self.home/'origin';origin.mkdir()
        def git(*args): return subprocess.check_output(['git',*args],cwd=origin,text=True).strip()
        git('init','-q');git('config','user.email','offline@example.invalid');git('config','user.name','Offline')
        (origin/'file').write_text('base');git('add','.');git('commit','-qm','base');base=git('rev-parse','HEAD')
        (origin/'file').write_text('head');git('commit','-qam','head');head=git('rev-parse','HEAD')
        git('update-ref','refs/pull/17/head',head);git('remote','add','origin',str(origin))
        options=self.config.ops.model_copy(deep=True);options.repo_path=str(origin)
        pr=copy.deepcopy(self.pr);pr['head']['sha']=head;pr['base']['sha']=base
        task=self.home/'task';task.mkdir()
        observed=[]
        def runner(command,**kw):
            if command[0]=='git': return run(command,**kw)
            observed.append(kw['cwd']);self.assertNotEqual(kw['cwd'],origin)
            self.assertEqual((kw['cwd']/'file').read_text(),'head')
            self.assertEqual(kw['env']['JOB_AGENT_TESTING'],'1')
            self.assertEqual(kw['env']['JOB_AGENT_DEPLOY_REHEARSE'],'1')
            self.assertNotEqual(kw['env']['JOB_AGENT_HOME'],str(self.home))
            self.assertNotIn('OPENAI_API_KEY',kw['env'])
            kw['log'].write('isolated CI substitute\n');return ''
        checks=LocalChecks(self.gh,options,runner=runner)
        self.assertTrue(checks.ci(pr,task));self.assertFalse(observed[0].exists())
        self.assertEqual(git('status','--porcelain'),'')
        self.assertEqual(self.gh.api.call_args.kwargs['data']['state'],'success')
        def fail(command,**kw):
            if command[0]=='git': return run(command,**kw)
            raise subprocess.TimeoutExpired(command,1)
        checks.run=fail
        self.assertFalse(checks.ci(pr,task))
        self.assertEqual(self.gh.api.call_args.kwargs['data']['state'],'failure')
        self.assertEqual(len(git('worktree','list','--porcelain').split('worktree ')),2)
        repair=self.home/'repair';repair.mkdir()
        checkout=checks.prepare_repair(pr,repair)
        self.assertEqual((checkout/'file').read_text(),'head')
        self.assertEqual(subprocess.check_output(['git','rev-parse','HEAD'],cwd=checkout,text=True).strip(),head)
        checks.git('worktree','remove','--force',str(checkout))

    def test_review_complete_merge_base_diff_contract_and_head_race(self):
        task=self.home/'review';task.mkdir()
        commands=[]
        def runner(command,**kw):
            commands.append((command,kw))
            if command[0]=='git':
                if 'merge-base' in command: return 'c'*40
                if '--name-only' in command: return 'example.py\0'
                if 'diff' in command: return 'diff --git a/example.py b/example.py\n+pass'
                return ''
            return '{"findings":[]}'
        checks=LocalChecks(self.gh,self.config.ops,runner=runner)
        checks.review(self.pr,task)
        diff_command=next(c for c,k in commands if '--binary' in c)
        self.assertIn('c'*40,diff_command);self.assertIn(SHA,diff_command)
        self.assertIn('UNTRUSTED GIT DIFF',commands[-1][0][-1]);self.assertEqual(commands[-1][1]['cwd'],task)
        self.assertIn('job-agent-review-result',self.gh.api.call_args.kwargs['data']['body'])
        self.gh.pr.return_value=copy.deepcopy(self.pr);self.gh.pr.return_value['head']['sha']='e'*40
        with self.assertRaises(ValueError): checks.review(self.pr,task)
        checks.run=lambda *a,**k: 'invalid'
        with self.assertRaises(ValueError): checks.review(self.pr,task)

    def test_runner_stdin_eof_and_process_timeout(self):
        out=run([sys.executable,'-c','import sys; assert sys.stdin.read()==""; print("ok")'],cwd=self.home)
        self.assertEqual(out.strip(),'ok')
        with self.assertRaises(subprocess.TimeoutExpired):
            run([sys.executable,'-c','import time; time.sleep(30)'],cwd=self.home,timeout=.05)

    def test_local_evidence_does_not_query_actions(self):
        listed=[{'id':2,'context':CONTEXT,'state':'success','creator':{'login':'owner'}}]
        # The combined status has no creator; the per-commit list does.
        github=GitHub('owner/repo');github.api=Mock(side_effect=[[],[],[],{'sha':SHA,'statuses':[{'context':CONTEXT,'state':'success'}]},listed,{'object':{'sha':BASE}}])
        pr={**self.pr,'changed_files':0}
        evidence=github.evidence(pr,local=True)
        self.assertFalse(any('check-runs' in c.args[0] for c in github.api.call_args_list))
        self.assertEqual(evidence[4]['statuses'][0]['creator']['login'],'owner')

    def test_deploy_switch_stops_after_merge(self):
        deployer=Mock();self.c.deployer=deployer
        self.c.perform_deploy({},'c'*40,AT);deployer.assert_not_called()


if __name__ == '__main__': unittest.main()
