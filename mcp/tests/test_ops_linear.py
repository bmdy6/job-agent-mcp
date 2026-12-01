import os
import unittest
from unittest.mock import Mock, patch

from job_agent.config.ops import LinearSync
from job_agent.ops.check import problem
from job_agent.ops.controller import Controller
from job_agent.ops.github import GitHubRemoteError
from job_agent.ops.linear import sync
from job_agent.ops.linear_mcp import CodexMCP, Linear
import test_auto_ops as baseline
from test_auto_ops import AT

TARGET = 'b4a63df9-994d-4c47-843b-3eb84f860a0f'
COMMENT = 'a93e6979-6457-4a97-adbc-7d6d29cb7358'
ACTOR = '40df519a-2c95-4f15-976a-02e29433e693'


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

    def test_empty_enabled_tick_does_not_start_app_server(self):
        self.enable()
        controller = self.control()
        with patch('job_agent.ops.linear_mcp.subprocess.Popen') as process:
            controller.tick(AT)
        process.assert_not_called()

    def test_enabled_tick_syncs_without_assigning_or_launching_repairs(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        with patch('job_agent.ops.linear.Linear') as client:
            client.return_value.find.return_value = None
            client.return_value.create.return_value = COMMENT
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
        with patch('job_agent.ops.linear.Linear') as client:
            client.return_value.find.return_value = None
            client.return_value.create.return_value = COMMENT
            controller.tick(AT)
            controller.tick(AT + 1)
        controller.github.create_issue.assert_called_once()
        controller.fixer.assert_called_once()
        client.return_value.create.assert_called_once()
        self.assertEqual(item['issue'], 40)
        self.assertEqual(item['attempts'], 1)
        self.assertIn('fixing', client.return_value.create.call_args.args[1])

    def test_github_failures_do_not_prevent_projection_or_change_dispatch_guards(self):
        self.enable()
        for failure, reason in (('issues', 'page_structure'), ('prs', 'browser_timeout')):
            with self.subTest(failure=failure):
                self.config.ops.auto_fix = True
                controller = self.control()
                item = self.item(controller, reason)
                getattr(controller.github, failure).side_effect = GitHubRemoteError('transport')
                with patch('job_agent.ops.linear.Linear') as client:
                    client.return_value.find.return_value = None
                    client.return_value.create.return_value = COMMENT
                    controller.tick(AT)  # Remote failure is isolated; projection still runs.
                self.assertEqual(item['linear_sync']['status'], 'synced')
                if failure == 'issues':
                    controller.fixer.assert_not_called()
                else:
                    controller.fixer.assert_called_once()  # Verified independent queued work progresses.

    def test_unknown_creation_result_is_reconciled_on_restart(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        client = Mock()
        remote = {}

        def lookup(target, marker, known_id):
            self.assertEqual(target, TARGET)
            return remote.get(marker)

        def create(target, body):
            self.assertEqual(target, TARGET)
            saved = self.control().data['items'][item['finding']['fingerprint']]
            self.assertEqual(saved['linear_sync']['status'], 'pending')
            self.assertTrue(saved['linear_sync']['create_inflight'])
            self.assertNotIn('Private applicant data', body)
            remote[body.splitlines()[0]] = {'id': COMMENT, 'body': body}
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
        self.assertEqual(client.update.call_args.args[0], COMMENT)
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
        client.create.return_value = COMMENT
        sync(controller, AT, client=client)
        ident, body = COMMENT, client.create.call_args.args[1]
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
        self.assertEqual(item['linear_sync']['status'], 'create_unconfirmed')
        self.assertNotIn('id', item['linear_sync'])
        sync(self.control(), AT + 600, client=client)
        client.create.assert_called_once()
        remote_body = client.create.call_args.args[1]
        self.config.ops.linear.issue_id = 'a93e6979-6457-4a97-adbc-7d6d29cb7358'
        restarted = self.control()
        item = restarted.data['items'][item['finding']['fingerprint']]
        item['phase'] = 'resolved'
        restarted.persist()
        sync(restarted, AT + 601, client=client)
        self.assertEqual(client.create.call_count, 1)
        client.update.assert_not_called()
        self.assertEqual(item['linear_sync']['status'], 'target_mismatch')
        self.config.ops.linear.issue_id = TARGET
        client.find.return_value = {'id': COMMENT, 'body': remote_body}
        sync(self.control(), AT + 902, client=client)
        self.assertEqual(client.update.call_args.args[0], COMMENT)
        self.assertIn('resolved', client.update.call_args.args[1])

    def test_a_missing_known_comment_is_held_without_recreation(self):
        self.enable()
        controller = self.control()
        item = self.item(controller)
        client = Mock()
        client.find.return_value = None
        client.create.return_value = COMMENT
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
        client.create.return_value = COMMENT
        sync(controller, AT, client=client)
        ident, body = COMMENT, client.create.call_args.args[1]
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


class LinearTransportTests(unittest.TestCase):
    def test_app_server_starts_ephemeral_thread_and_calls_only_mcp(self):
        client = CodexMCP('fixture')
        replies = ({}, {'thread': {'id': 'ephemeral-thread'}}, {
            'content': [{'type': 'text', 'text': '{"uuid":"' + TARGET + '"}'}],
        })
        with patch('job_agent.ops.linear_mcp.subprocess.Popen') as process, \
             patch('job_agent.ops.linear_mcp.threading.Thread'), \
             patch.dict(os.environ, {'HOME': '/tmp/test-user', 'PATH': '/tmp/bin',
                                     'HTTPS_PROXY': 'https://proxy.example.invalid',
                                     'FAKE_DELIVERY_KEY': 'fixture', 'FAKE_TG_TOKEN': 'fixture'}, clear=True), \
             patch.object(client, '_rpc', side_effect=replies) as rpc, \
             patch.object(client, '_send') as send:
            self.assertEqual(client.tool('get_issue', {'id': TARGET}), {'uuid': TARGET})
        self.assertEqual(process.call_args.args[0], ['codex', 'app-server', '--listen', 'stdio://'])
        self.assertEqual(process.call_args.kwargs['env'], {
            'HOME': '/tmp/test-user', 'PATH': '/tmp/bin', 'HTTPS_PROXY': 'https://proxy.example.invalid',
        })
        self.assertEqual([call.args[0] for call in rpc.call_args_list],
                         ['initialize', 'thread/start', 'mcpServer/tool/call'])
        self.assertTrue(rpc.call_args_list[1].args[1]['ephemeral'])
        self.assertEqual(rpc.call_args.args[1]['server'], 'fixture')
        self.assertEqual(send.call_args.args[0], {'method': 'initialized'})

    def test_lookup_follows_cursor_and_confirms_authenticated_author(self):
        bridge = Mock()
        marker = 'fixture-marker'
        bridge.tool.side_effect = [
            {'uuid': TARGET},
            {'comments': [], 'hasNextPage': True, 'cursor': 'cursor-2'},
            {'comments': [{'id': COMMENT, 'body': marker + '\n\nstate', 'author': {'id': ACTOR}}],
             'hasNextPage': False, 'cursor': None},
            {'id': ACTOR},
        ]
        client = Linear('fixture', bridge=bridge)
        self.assertEqual(client.find(TARGET, marker, None), {'id': COMMENT, 'body': marker + '\n\nstate'})
        self.assertEqual(bridge.tool.call_args_list[2].args[1]['cursor'], 'cursor-2')
        self.assertEqual(bridge.tool.call_args_list[3].args, ('get_user', {'query': 'me'}))
        self.assertIsNone(client.find(TARGET, 'another-marker', None))
        self.assertEqual(bridge.tool.call_count, 4)

    def test_ambiguous_page_or_author_never_adopts_comment(self):
        bridge = Mock()
        client = Linear('fixture', bridge=bridge)
        bridge.tool.side_effect = [{'uuid': TARGET}, {'comments': [], 'hasNextPage': True}]
        with self.assertRaisesRegex(RuntimeError, 'list_incomplete'):
            client.find(TARGET, 'marker', None)
        bridge.tool.side_effect = [
            {'uuid': TARGET}, {'comments': [{'id': COMMENT, 'body': 'marker', 'author': {'id': TARGET}}],
                               'hasNextPage': False}, {'id': ACTOR},
        ]
        with self.assertRaisesRegex(RuntimeError, 'author_unverified'):
            client.find(TARGET, 'marker', None)
        self.assertNotIn('save_comment', [call.args[0] for call in bridge.tool.call_args_list])

    def test_target_can_be_verified_by_uuid_id_without_separate_uuid_field(self):
        bridge = Mock()
        bridge.tool.side_effect = [
            {'id': TARGET}, {'comments': [], 'hasNextPage': False},
        ]
        self.assertIsNone(Linear('fixture', bridge=bridge).find(TARGET, 'marker', None))
        self.assertEqual(bridge.tool.call_args.args, ('list_comments', {'issueId': TARGET, 'limit': 100}))

    def test_create_and_update_require_confirmed_remote_comment_id(self):
        bridge = Mock()
        bridge.tool.return_value = {'id': COMMENT}
        client = Linear('fixture', bridge=bridge)
        self.assertEqual(client.create(TARGET, 'body'), COMMENT)
        self.assertEqual(bridge.tool.call_args.args, ('save_comment', {'issueId': TARGET, 'body': 'body'}))
        client.update(COMMENT, 'new')
        self.assertEqual(bridge.tool.call_args.args, ('save_comment', {'id': COMMENT, 'body': 'new'}))
        bridge.tool.return_value = {'id': TARGET}
        with self.assertRaisesRegex(RuntimeError, 'unconfirmed'):
            client.update(COMMENT, 'newer')
