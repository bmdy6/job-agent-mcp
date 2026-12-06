"""Uncertain external effects are reconciled, never replayed (synthetic only)."""
import copy
import json
import io
from contextlib import redirect_stdout
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.ops.check import problem
from job_agent.ops.controller import Controller
from job_agent.ops.github import GitHubCommandError
from job_agent.store import Store
from test_auto_ops import pr_fixture, issue_fixture, evidence_fixture, SHA, BASE, MERGE, AT


def unavailable(method='GET'):
    return GitHubCommandError(subprocess.CalledProcessError(1, 'gh', stderr='EOF'), method, 'issues')


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.store = Store(self.home / 'jobs.sqlite3')
        self.addCleanup(self.store.close)
        self.config = Settings(ops={'enabled': True, 'auto_fix': True, 'auto_merge': True,
            'repository': 'owner/repo', 'repo_path': str(self.home), 'gate': {'mode': 'github'}})
        self.gh = Mock()
        def api(endpoint, **kwargs):
            if endpoint == '/user': return {'id':18}
            if endpoint == 'git/ref/heads/main': return {'object':{'sha':MERGE}}
            if endpoint == f'compare/{BASE}...{MERGE}':
                return {'status':'ahead','merge_base_commit':{'sha':BASE}}
            raise AssertionError(endpoint)
        self.gh.api.side_effect = api
        self.gh.prs.return_value = []
        self.c = Controller(self.store, self.config, self.home, github=self.gh, deployer=Mock())
        self.finding = problem('boss', 'receipt_unknown', 'mcp/job_agent/service/daily.py')
        self.fp = self.finding['fingerprint']
        self.c.discover({'run_id': 'synthetic', 'problems': [self.finding]}, AT)
        self.item = self.c.data['items'][self.fp]
        self.issue = {**issue_fixture(9, self.fp), 'labels': [{'name': 'auto-ops'}]}
        self.gh.issues.return_value = [self.issue]

    def held(self):
        self.c.assign_issues()
        self.item.update(phase='held', pr=17, head=SHA, pr_repository='owner/repo',
                         pr_identity={'repository': 'owner/repo', 'number': 17},
                         mutation_intent=dict(action='merge', repository='owner/repo',
                             pr=17, head=SHA, base=BASE, gate='ready'))
        self.gh.pr.return_value = {**pr_fixture(), 'merged': True, 'merge_commit_sha': MERGE}

    def test_assign_read_failure_does_not_starve_prs_or_queue(self):
        self.gh.issues.side_effect = unavailable()
        with patch.object(self.c, 'poll_prs') as prs, patch.object(self.c, 'start_queue') as queue:
            self.c.tick(AT)
        prs.assert_called_once()
        self.assertEqual(queue.call_count, 2)
        self.assertFalse(self.c.verified_issues)

    def test_one_issue_mutation_failure_does_not_starve_other_issue(self):
        second = problem('zhilian', 'receipt_unknown', 'mcp/job_agent/service/daily.py')
        self.c.discover({'run_id': 'second', 'problems': [second]}, AT)
        other = self.c.data['items'][second['fingerprint']]
        self.gh.issues.return_value.append({**issue_fixture(10, second['fingerprint']), 'labels': [{'name': 'auto-ops'}]})
        self.gh.incident_labels.side_effect = [unavailable('PUT'), None]
        self.c.assign_issues()
        self.assertEqual(other['issue'], 10)
        self.assertEqual(self.item['phase'], 'queued')

    def test_legacy_held_merge_is_read_only_then_awaits_deploy(self):
        self.held()
        self.c.poll_prs(AT)
        self.assertEqual(self.item['phase'], 'awaiting_deploy')
        self.assertEqual(self.item['merge_sha'], MERGE)
        self.gh.merge.assert_not_called()
        self.c.deployer.assert_not_called()

    def test_open_or_inconsistent_pr_remains_held_even_after_long_time(self):
        self.held()
        good = copy.deepcopy(self.gh.pr.return_value)
        variants = [dict(merged=False), dict(number=18), dict(labels=[]),
                    dict(head={'sha': BASE, 'repo': {'full_name': 'owner/repo'}}),
                    dict(base={'ref': 'main', 'repo': {'full_name': 'other/repo'}}),
                    dict(author_association='NONE'), dict(merge_commit_sha='invalid')]
        for delta in variants:
            with self.subTest(delta=delta):
                self.gh.pr.return_value = {**good, **delta}
                self.c.poll_prs(AT + 1000000)
                self.assertEqual(self.item['phase'], 'held')
        self.gh.merge.assert_not_called()
        self.c.deployer.assert_not_called()

    def test_failed_exact_get_does_not_stop_other_item(self):
        self.held()
        self.gh.pr.side_effect = unavailable()
        second = {**copy.deepcopy(self.item), 'phase': 'awaiting_deploy', 'merge_sha': MERGE}
        self.c.data['items']['second'] = second
        self.c.verified_issues['second'] = ('owner/repo', 9)
        with patch.object(self.c, 'perform_deploy') as deploy:
            self.c.poll_prs(AT)
        deploy.assert_called_once_with(second, MERGE, AT)
        self.assertEqual(self.item['phase'], 'held')

    def test_deployment_unknown_never_replayed(self):
        self.held()
        self.item['phase'] = 'deploying'
        self.c.poll_prs(AT)
        self.c.poll_prs(AT + 1000000)
        self.c.deployer.assert_not_called()
        self.assertEqual(self.item['phase'], 'held')

    def test_held_issue_binds_only_unique_trusted_existing_effect(self):
        self.item.update(phase='held', issue_repository='owner/repo')
        self.c.assign_issues()
        self.assertEqual((self.item['issue'], self.item['phase']), (9, 'queued'))
        self.gh.create_issue.assert_not_called()

    def test_absent_issue_or_untrusted_identity_never_reposts(self):
        for issues in [[], [{**self.issue, 'user': {'id': 999}}], [self.issue, self.issue]]:
            self.item.update(phase='held', issue_repository='owner/repo')
            self.gh.issues.return_value = issues
            self.c.assign_issues()
            self.assertEqual(self.item['phase'], 'held')
        self.gh.create_issue.assert_not_called()

    def test_intent_pins_fresh_head_and_base_before_merge(self):
        self.c.assign_issues()
        self.item['phase'] = 'awaiting_pr'
        pr = pr_fixture()
        self.gh.prs.return_value = [pr]
        self.gh.pr.return_value = pr
        self.gh.evidence.return_value = ([{'filename': 'example.py'}],)
        self.gh.merge.side_effect = unavailable('PUT')
        with patch.object(self.c, 'current_gate', return_value=(True, 'ready')):
            self.c.poll_prs(AT)
        self.assertEqual(self.item['mutation_intent'], {'action': 'merge', 'repository': 'owner/repo',
            'pr': 17, 'head': SHA, 'base': BASE, 'gate': 'ready'})
        self.assertEqual(self.item['phase'], 'merging')

    def test_recovery_entry_only_reads_remote_and_never_sends_notification(self):
        self.held()
        self.gh.reset_mock()
        with patch('job_agent.ops.controller.drain') as drain:
            self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'], 'awaiting_deploy')
        self.assertEqual([c.args[0] for c in self.gh.api.call_args_list],
            ['/user',f'compare/{BASE}...{MERGE}','git/ref/heads/main'])
        self.gh.create_issue.assert_not_called()
        self.gh.incident_labels.assert_not_called()
        self.gh.close_issue.assert_not_called()
        self.gh.reopen_issue.assert_not_called()
        self.gh.merge.assert_not_called()
        self.c.deployer.assert_not_called()
        drain.assert_not_called()

    def test_failed_list_is_not_no_unique_pr_evidence(self):
        self.c.assign_issues()
        self.item.update(phase='awaiting_pr', updated_at=AT - 10000)
        self.gh.prs.side_effect = unavailable()
        self.c.poll_prs(AT)
        self.assertEqual(self.item['phase'], 'awaiting_pr')
        self.assertNotIn('last_failure', self.item)

    def test_failed_merge_read_is_isolated_and_not_replayed(self):
        self.held()
        self.item['phase'] = 'merging'
        self.gh.pr.side_effect = unavailable()
        self.c.poll_prs(AT)
        self.assertEqual(self.item['phase'], 'held')
        self.c.poll_prs(AT + 100000)
        self.gh.merge.assert_not_called()
        self.c.deployer.assert_not_called()

    def test_untrusted_issue_labels_fail_closed(self):
        self.held()
        self.issue['labels'] = []
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'], 'held')
        self.c.deployer.assert_not_called()

    def test_new_merge_intent_is_not_created_when_fresh_base_moves(self):
        self.c.assign_issues()
        self.item['phase'] = 'awaiting_pr'
        pr = pr_fixture()
        self.gh.prs.return_value = [pr]
        self.gh.pr.side_effect = [pr, {**pr, 'base': {**pr['base'], 'sha': MERGE}}]
        self.gh.evidence.return_value = ([{'filename': 'example.py'}],)
        with patch.object(self.c, 'current_gate', return_value=(True, 'ready')):
            self.c.poll_prs(AT)
        self.gh.merge.assert_not_called()
        self.assertNotIn('mutation_intent', self.item)

    def test_recovery_cli_uses_controller_lock_and_never_drains(self):
        from argparse import Namespace
        from job_agent.ops import cli
        from job_agent.ops.controller import lock
        with patch.object(cli, 'job_agent_home', return_value=self.home), \
             patch.object(cli, 'load_config', return_value=self.config), \
             patch.object(cli, 'Controller') as controller, patch.object(cli, 'drain') as drain:
            with lock(self.home) as acquired:
                self.assertTrue(acquired)
                cli.run(Namespace(ops_action='reconcile-uncertain'))
                controller.assert_not_called()
            controller.return_value.reconcile_uncertain.return_value={'status':'held','held':1}
            cli.run(Namespace(ops_action='reconcile-uncertain'))
            controller.return_value.reconcile_uncertain.assert_called_once()
            drain.assert_not_called()

    def test_recovery_binds_lost_create_without_remote_mutations(self):
        self.item.update(phase='held', issue_repository='owner/repo')
        self.c.reconcile_uncertain(AT)
        self.assertEqual((self.item['issue'], self.item['phase']), (9, 'queued'))
        self.gh.incident_labels.assert_not_called()
        self.gh.create_issue.assert_not_called()
        self.gh.reopen_issue.assert_not_called()

    def test_local_get_failure_isolated_to_its_pr(self):
        self.config.ops.gate.mode = 'local'
        self.config.ops.review_login = 'synthetic'
        first, second = pr_fixture(), {**pr_fixture(), 'number': 18}
        self.gh.pr.side_effect = [unavailable(), second]
        self.gh.evidence.return_value = evidence_fixture()
        with patch('job_agent.ops.controller.merge_gate', return_value=(False, 'untrusted_or_stale_pr')), \
             patch('job_agent.ops.controller.stale_base', return_value=False):
            self.c.poll_local([first, second], AT)
        self.assertEqual(self.gh.pr.call_count, 2)
        self.gh.evidence.assert_called_once_with(second, local=True)

    def test_held_without_merge_provenance_is_not_adopted(self):
        self.held()
        self.item.pop('mutation_intent')
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'held')
        self.gh.pr.assert_not_called()

    def test_legacy_mutation_marker_requires_pinned_reviewed_receipt(self):
        self.held()
        self.item.pop('mutation_intent')
        self.item['gate']='ready'
        self.c.data['local_prs']={'17':dict(repository='owner/repo',head=SHA,base=BASE)}
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'held')
        self.c.notify('mutation-unknown:17','Synthetic uncertain mutation')
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'awaiting_deploy')
        self.gh.merge.assert_not_called()

    def test_invalid_intent_base_gate_and_issue_remain_held(self):
        self.held()
        for change in [dict(base='bad'),dict(gate='blocked'),dict(head=BASE),dict(pr=18)]:
            with self.subTest(change=change):
                self.item['mutation_intent'].update(action='merge',repository='owner/repo',
                    pr=17,head=SHA,base=BASE,gate='ready')
                self.item['mutation_intent'].update(change)
                self.c.reconcile_uncertain(AT)
                self.assertEqual(self.item['phase'],'held')
        self.item['mutation_intent'].update(base=BASE,gate='ready',head=SHA,pr=17)
        self.gh.pr.return_value['body']='Closes '+'#'+str(90)
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'held')

    def test_approved_base_must_be_in_confirmed_merge(self):
        self.held()
        api=self.gh.api.side_effect
        self.gh.api.side_effect=lambda e,**kw: ({'status':'diverged','merge_base_commit':{'sha':SHA}}
                                               if e.startswith('compare/') else api(e,**kw))
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'held')
        self.assertNotIn('merge_sha',self.item)

    def test_newer_main_holds_old_target_without_deploy_or_breaker(self):
        self.held()
        api=self.gh.api.side_effect
        self.gh.api.side_effect=lambda e,**kw: ({'object':{'sha':'d'*40}}
                                               if e=='git/ref/heads/main' else api(e,**kw))
        result=self.c.reconcile_uncertain(AT)
        self.assertEqual((result['status'],self.item['phase']),('held','held'))
        self.assertEqual(self.item['merge_sha'],MERGE)
        self.c.poll_prs(AT+1)
        self.c.deployer.assert_not_called()
        self.assertNotIn('breaker',self.c.data)

    def release(self, revision):
        runtime=self.home/'runtime'/revision[:12]
        runtime.mkdir(parents=True)
        (runtime/'deployment.json').write_text(json.dumps(dict(commit=revision,ready=True)))
        (runtime.parent/'current').symlink_to(runtime)
        (self.home/'deployment-state.json').write_text(json.dumps(dict(history=['synthetic-release'])))
        folder=self.home/'deployments/synthetic-release'
        folder.mkdir(parents=True)
        outcome=dict(status='deployed',commit=revision,runtime=str(runtime),
                     health=dict(state='running',started_at=AT,last_poll_at=AT+1))
        (folder/'outcome.json').write_text(json.dumps(outcome))
        return folder/'outcome.json'

    def test_healthy_deployed_descendant_is_adopted_without_old_deploy(self):
        self.held()
        revision='d'*40
        self.release(revision)
        api=self.gh.api.side_effect
        self.gh.api.side_effect=lambda e,**kw: ({'object':{'sha':revision}}
                                               if e=='git/ref/heads/main' else api(e,**kw))
        def git(args,**kwargs):
            return subprocess.CompletedProcess(args,0,'https://github.com/owner/repo.git' if args[1]=='remote' else '')
        with patch('job_agent.ops.controller.subprocess.run',side_effect=git) as run:
            result=self.c.reconcile_uncertain(AT)
        self.assertEqual((result['advanced'],self.item['phase']),(1,'verifying'))
        self.assertEqual(self.item['released_sha'],revision)
        self.assertIn(['git','merge-base','--is-ancestor',MERGE,revision],[c.args[0] for c in run.call_args_list])
        self.c.deployer.assert_not_called()

    def test_unknown_deploy_adopts_only_matching_healthy_release(self):
        self.held()
        self.item.update(phase='deploying',merge_sha=MERGE,
            mutation_intent=dict(action='deploy',repository='owner/repo',pr=17,sha=MERGE))
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'held')
        path=self.release(MERGE)
        with patch('job_agent.ops.controller.subprocess.run',return_value=
                   subprocess.CompletedProcess([],0,'https://github.com/owner/repo.git')):
            self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'verifying')
        self.c.deployer.assert_not_called()
        self.assertTrue(path.exists())

    def test_remote_summary_is_per_pass_and_local_errors_propagate(self):
        self.held()
        self.gh.pr.side_effect=unavailable()
        result=self.c.reconcile_uncertain(AT)
        self.assertEqual((result['status'],result['failed']),('partial',1))
        self.assertEqual(result['errors'][0]['stage'],'reconcile_pr')
        self.gh.pr.side_effect=None
        result=self.c.reconcile_uncertain(AT+1)
        self.assertEqual(result['failed'],0)
        self.assertNotIn('remote_error',self.item)
        self.item['phase']='held'
        self.item.pop('merge_sha')
        for error in [ValueError('local bug'),OSError('local disk')]:
            self.gh.pr.side_effect=error
            with self.assertRaises(type(error)):
                self.c.reconcile_uncertain(AT+2)

    def test_duplicate_reconcile_does_not_create_diagnostic_items(self):
        self.item.update(phase='held',issue_repository='owner/repo')
        self.gh.issues.return_value=[self.issue,self.issue]
        self.c.reconcile_uncertain(AT)
        self.assertEqual(len(self.c.data['items']),1)
        self.assertEqual(self.item['phase'],'held')

    def test_busy_cli_is_explicit_and_does_not_open_store(self):
        from argparse import Namespace
        from job_agent.ops import cli
        from job_agent.ops.controller import lock
        with patch.object(cli,'job_agent_home',return_value=self.home), \
             patch.object(cli,'load_config',return_value=self.config), \
             patch.object(cli,'Store') as store, redirect_stdout(io.StringIO()) as out:
            with lock(self.home):
                code=cli.run(Namespace(ops_action='reconcile-uncertain'))
            self.assertEqual(code,75)
            self.assertEqual(json.loads(out.getvalue()),dict(status='held',reason='controller_busy'))
            store.assert_not_called()

    def test_real_git_ancestry_and_unrelated_release_fail_closed(self):
        repo=self.home/'repo'
        repo.mkdir()
        def git(*args):
            return subprocess.run(['git',*args],cwd=repo,text=True,capture_output=True,check=True).stdout.strip()
        git('init','-q')
        git('config','user.name','Synthetic Test')
        git('config','user.email','synthetic@example.invalid')
        git('remote','add','origin','https://github.com/owner/repo.git')
        git('commit','--allow-empty','-qm','synthetic base')
        merged=git('rev-parse','HEAD')
        git('commit','--allow-empty','-qm','synthetic descendant')
        revision=git('rev-parse','HEAD')
        self.config.ops.repo_path=str(repo)
        outcome=self.release(revision)
        self.assertEqual(self.c.release_evidence(merged,revision)['sha'],revision)
        self.assertIsNone(self.c.release_evidence(revision,merged))
        git('remote','set-url','origin','https://github.com/other/repo.git')
        self.assertIsNone(self.c.release_evidence(merged,revision))
        git('remote','set-url','origin','https://evilgithub.com/owner/repo.git')
        self.assertIsNone(self.c.release_evidence(merged,revision))
        git('remote','set-url','origin','https://github.com/owner/repo.git')
        data=json.loads(outcome.read_text())
        data['status']='failed_restored'
        outcome.write_text(json.dumps(data))
        self.assertIsNone(self.c.release_evidence(merged,revision))

    def test_confirmed_merge_can_adopt_later_release_after_hold(self):
        self.held()
        api=self.gh.api.side_effect
        revision='d'*40
        self.gh.api.side_effect=lambda e,**kw: ({'object':{'sha':revision}}
                                               if e=='git/ref/heads/main' else api(e,**kw))
        self.c.reconcile_uncertain(AT)
        self.assertEqual(self.item['phase'],'held')
        self.release(revision)
        with patch('job_agent.ops.controller.subprocess.run',return_value=
                   subprocess.CompletedProcess([],0,'https://github.com/owner/repo.git')):
            self.c.reconcile_uncertain(AT+1)
        self.assertEqual(self.item['phase'],'verifying')
        self.c.deployer.assert_not_called()

    def test_poll_and_cli_report_partial_without_starving_other_work(self):
        from argparse import Namespace
        from job_agent.ops import cli
        from job_agent.ops.controller import _poll
        self.config.ops.check_times=[]
        self.config.ops.reply_times=[]
        self.gh.issues.side_effect=unavailable()
        with patch.object(self.c,'start_queue') as queue:
            result=_poll(self.store,self.config,self.home,AT,controller=self.c)
        self.assertEqual(result['status'],'partial')
        self.assertEqual(queue.call_count,2)
        with patch.object(cli,'job_agent_home',return_value=self.home), \
             patch.object(cli,'load_config',return_value=self.config), \
             patch.object(cli,'poll',return_value=result),patch.object(cli,'drain'), \
             redirect_stdout(io.StringIO()) as out:
            code=cli.run(Namespace(ops_action='poll'))
        self.assertEqual(code,75)
        self.assertEqual(json.loads(out.getvalue())['status'],'partial')

    def test_mismatched_or_failed_health_never_adopts_unknown_deploy(self):
        self.held()
        self.item.update(phase='deploying',merge_sha=MERGE,
            mutation_intent=dict(action='deploy',repository='owner/repo',pr=17,sha=MERGE))
        path=self.release(MERGE)
        good=json.loads(path.read_text())
        for delta in [dict(commit=BASE),dict(status='failed_restored'),dict(health={}),
                      dict(health=dict(state='idle',started_at=AT,last_poll_at=AT+1)),
                      dict(health=dict(state='running',started_at=AT,last_poll_at=AT-1))]:
            with self.subTest(delta=delta):
                path.write_text(json.dumps({**good,**delta}))
                self.c.reconcile_uncertain(AT)
                self.assertEqual(self.item['phase'],'held')
        self.c.deployer.assert_not_called()
