import unittest
from unittest.mock import Mock, patch

from job_agent.config.ops import LinearSync
from job_agent.ops.check import problem
from job_agent.ops.controller import Controller
from job_agent.ops.linear import Linear, read_key, sync
import test_auto_ops as baseline
from test_auto_ops import AT

TARGET = 'b4a63df9-994d-4c47-843b-3eb84f860a0f'


class LinearTests(unittest.TestCase):
    setUp = baseline.OpsTests.setUp

    def control(self):
        gh = Mock()
        issues = []
        gh.issues.side_effect = lambda: issues.copy()
        gh.prs.return_value = []
        gh.api.return_value = {'id': 18}

        def create(finding, _run_id):
            issue = {'number': 40, 'repository_url': 'https://api.github.com/repos/owner/repo',
                     'body': '<!-- job-agent-ops:' + finding['fingerprint'] + ' -->',
                     'user': {'id': 18}}
            issues.append(issue)
            return issue

        gh.create_issue.side_effect = create
        return Controller(self.store, self.config, self.home, github=gh, fixer=Mock(return_value=1))

    def item(self, controller, reason='page_structure'):
        finding = problem('boss', reason, 'mcp/job_agent/service/daily.py')
        finding['body'] = 'Private applicant data'
        controller.discover({'run_id': 'synthetic:' + reason, 'problems': [finding]}, AT)
        return controller.data['items'][finding['fingerprint']]

    def enable(self):
        self.config.ops.linear = LinearSync(enabled=True, issue_id=TARGET)

    def test_disabled_creates_no_transport(self):
        controller = self.control()
        self.item(controller)
        with patch('job_agent.ops.linear.Linear') as client:
            controller.tick(AT)
        client.assert_not_called()
        controller.fixer.assert_not_called()

    def test_enabled_tick_syncs_without_assigning_or_launching_repairs(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        with patch('job_agent.ops.linear.read_key', return_value='fixture'), \
             patch('job_agent.ops.linear.Linear') as client:
            client.return_value.find.return_value = None
            controller.tick(AT)
            controller.tick(AT + 1)
        client.return_value.create.assert_called_once()
        controller.github.create_issue.assert_not_called()
        controller.fixer.assert_not_called()
        self.assertEqual(item['linear_sync']['status'], 'synced')

    def test_sync_uses_the_existing_dispatch_and_keeps_the_same_issue(self):
        self.enable()
        self.config.ops.auto_fix = True
        controller = self.control()
        item = self.item(controller)
        with patch('job_agent.ops.linear.read_key', return_value='fixture'), \
             patch('job_agent.ops.linear.Linear') as client:
            client.return_value.find.return_value = None
            controller.tick(AT)
            controller.tick(AT + 1)
        controller.github.create_issue.assert_called_once()
        controller.fixer.assert_called_once()
        client.return_value.create.assert_called_once()
        self.assertEqual(item['issue'], 40)
        self.assertEqual(item['attempts'], 1)
        self.assertIn('fixing', client.return_value.create.call_args.args[2])

    def test_github_failures_do_not_prevent_projection_or_change_dispatch_guards(self):
        self.enable()
        for failure, reason in (('issues', 'page_structure'), ('prs', 'browser_timeout')):
            with self.subTest(failure=failure):
                self.config.ops.auto_fix = True
                controller = self.control()
                item = self.item(controller, reason)
                getattr(controller.github, failure).side_effect = TimeoutError('github failed')
                with patch('job_agent.ops.linear.read_key', return_value='fixture'), \
                     patch('job_agent.ops.linear.Linear') as client:
                    client.return_value.find.return_value = None
                    with self.assertRaisesRegex(TimeoutError, 'github failed'):
                        controller.tick(AT)
                self.assertEqual(item['linear_sync']['status'], 'synced')
                controller.fixer.assert_not_called()

    def test_unknown_creation_result_is_reconciled_on_restart(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        client = Mock()
        remote = {}

        def lookup(target, ident):
            self.assertEqual(target, TARGET)
            return remote.get(ident)

        def create(target, ident, body):
            self.assertEqual(target, TARGET)
            saved = self.control().data['items'][item['finding']['fingerprint']]
            self.assertEqual(saved['linear_sync']['status'], 'pending')
            self.assertNotIn('Private applicant data', body)
            remote[ident] = {'id': ident, 'body': body, 'archivedAt': None}
            raise TimeoutError('private response must stay out of the receipt')

        client.find.side_effect = lookup
        client.create.side_effect = create
        sync(controller, AT, client=client)
        restarted = self.control()
        sync(restarted, AT + 3600, client=client)
        client.create.assert_called_once()
        client.update.assert_not_called()
        self.assertEqual(next(iter(restarted.data['items'].values()))['linear_sync']['status'], 'synced')
        item = next(iter(restarted.data['items'].values()))
        item['phase'] = 'resolved'
        restarted.persist()
        sync(restarted, AT + 3601, client=client)
        self.assertEqual(client.update.call_args.args[0], next(iter(remote)))
        self.assertIn('resolved', client.update.call_args.args[1])
        sync(self.control(), AT + 3602, client=client)
        client.update.assert_called_once()
        restarted.fixer.assert_not_called()

    def test_ignored_and_historical_resolved_without_binding_are_skipped(self):
        self.enable()
        controller = self.control()
        self.item(controller, 'job_closed')
        item = self.item(controller)
        item['phase'] = 'resolved'
        client = Mock()
        sync(controller, AT, client=client)
        client.find.assert_not_called()

    def test_published_incident_updates_to_ignored(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        client = Mock()
        client.find.return_value = None
        sync(controller, AT, client=client)
        ident, body = client.create.call_args.args[1:]
        client.find.return_value = {'id': ident, 'body': body, 'archivedAt': None}
        item['phase'] = 'ignored'
        sync(controller, AT + 1, client=client)
        client.create.assert_called_once()
        self.assertEqual(client.update.call_args.args[0], ident)
        self.assertIn('ignored', client.update.call_args.args[1])

    def test_retry_cooldown_and_changed_target_do_not_duplicate(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        client = Mock()
        client.find.return_value = None
        client.create.side_effect = TimeoutError
        sync(controller, AT, client=client)
        sync(self.control(), AT + 1, client=client)
        client.create.assert_called_once()
        ident = client.create.call_args.args[1]
        self.assertEqual(item['linear_sync']['id'], ident)
        client.create.side_effect = None
        sync(self.control(), AT + 600, client=client)
        self.assertEqual(client.create.call_args.args[1], ident)
        remote_body = client.create.call_args.args[2]
        self.config.ops.linear.issue_id = 'a93e6979-6457-4a97-adbc-7d6d29cb7358'
        restarted = self.control()
        item = restarted.data['items'][item['finding']['fingerprint']]
        item['phase'] = 'resolved'
        restarted.persist()
        sync(restarted, AT + 601, client=client)
        self.assertEqual(client.create.call_count, 2)
        client.update.assert_not_called()
        self.assertEqual(item['linear_sync']['status'], 'target_mismatch')
        self.config.ops.linear.issue_id = TARGET
        client.find.return_value = {'id': ident, 'body': remote_body, 'archivedAt': None}
        sync(self.control(), AT + 602, client=client)
        self.assertEqual(client.update.call_args.args[0], ident)
        self.assertIn('resolved', client.update.call_args.args[1])

    def test_a_missing_known_comment_is_held_without_recreation(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        client = Mock()
        client.find.return_value = None
        sync(controller, AT, client=client)
        item['phase'] = 'resolved'
        sync(controller, AT + 1, client=client)
        client.create.assert_called_once()
        client.update.assert_not_called()
        self.assertEqual(item['linear_sync']['status'], 'retry')

    def test_permanent_failures_cannot_starve_unattempted_incidents(self):
        self.enable()
        controller = self.control()
        for index in range(5):
            self.item(controller, 'fault_' + str(index))
        client = Mock()
        client.find.side_effect = TimeoutError
        sync(controller, AT, client=client)
        first_ids = {call.args[1] for call in client.find.call_args_list}
        self.assertEqual(len(first_ids), 3)
        client.find.reset_mock()
        sync(self.control(), AT + 300, client=client)
        second_ids = {call.args[1] for call in client.find.call_args_list}
        self.assertEqual(len(second_ids - first_ids), 2)

    def test_only_verified_repository_links_and_recovery_evidence_are_exported(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        item.update(issue=40, issue_repository='other/repo', pr=80,
                    pr_identity={'repository': 'other/repo', 'number': 80},
                    deployed_at=AT, verify_at=AT + 600)
        client = Mock()
        client.find.return_value = None
        sync(controller, AT, client=client)
        ident, body = client.create.call_args.args[1:]
        self.assertNotIn('github.com', body)
        self.assertIn('计划复核', body)
        client.find.return_value = {'id': ident, 'body': body, 'archivedAt': None}
        item.update(phase='resolved', verified_at=AT + 601, issue_repository='owner/repo',
                    pr_identity={'repository': 'owner/repo', 'number': 80})
        sync(controller, AT + 601, client=client)
        updated = client.update.call_args.args[1]
        self.assertIn('https://github.com/owner/repo/issues/40', updated)
        self.assertIn('https://github.com/owner/repo/pull/80', updated)
        self.assertIn('最近验证', updated)
        self.assertNotIn('other/repo', updated)

    def test_private_key_requires_owner_only_permissions_and_no_symlink(self):
        folder = self.home / 'ops'
        folder.mkdir()
        path = folder / 'linear.key'
        path.write_text('fixture\n')
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            read_key(self.home)
        path.chmod(0o600)
        self.assertEqual(read_key(self.home), 'fixture')
        real = path.rename(folder / 'elsewhere')
        path.symlink_to(real)
        with self.assertRaises(OSError):
            read_key(self.home)

    def test_linear_api_rejects_graphql_partial_success(self):
        response = Mock()
        response.json.return_value = {'data': {'commentCreate': {'success': True}}, 'errors': [{'message': 'private'}]}
        transport = Mock(return_value=response)
        client = Linear('fixture', post=transport)
        with self.assertRaisesRegex(RuntimeError, 'graphql'):
            client.create(TARGET, TARGET, 'synthetic')
        call = transport.call_args
        self.assertEqual(call.args, ('https://api.linear.app/graphql',))
        self.assertFalse(call.kwargs['follow_redirects'])
        self.assertEqual(call.kwargs['headers']['Authorization'], 'fixture')
        self.assertIn('commentCreate', call.kwargs['json']['query'])
        self.assertNotIn('issueCreate', call.kwargs['json']['query'])
