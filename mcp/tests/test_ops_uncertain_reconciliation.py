"""Uncertain external effects are reconciled, never replayed (synthetic only)."""
import copy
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
        self.gh.api.return_value = {'id': 18}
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
                         pr_identity={'repository': 'owner/repo', 'number': 17})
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
        self.gh.api.assert_called_once_with('/user')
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

    def test_unknown_branch_update_is_pinned_and_not_retried(self):
        self.config.ops.gate.mode = 'local'
        self.config.ops.review_login = 'synthetic'
        pr = pr_fixture()
        self.gh.pr.return_value = pr
        evidence = list(evidence_fixture())
        evidence[-1] = MERGE
        self.gh.evidence.return_value = evidence
        self.gh.update_branch.side_effect = unavailable('PUT')
        with patch('job_agent.ops.controller.merge_gate', return_value=(False, 'untrusted_or_stale_pr')):
            self.c.poll_local([pr], AT)
            self.c.poll_local([pr], AT + 1000000)
        self.gh.update_branch.assert_called_once_with(pr)
        self.assertEqual(self.c.data['local_prs']['17']['branch_update'],
            dict(head=SHA, base=BASE, target=MERGE, gate='untrusted_or_stale_pr'))
