import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, MagicMock

SCRIPTS = Path(__file__).parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location('autofix', SCRIPTS / 'autofix.py')
fix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fix)


class SafetyTests(unittest.TestCase):
    def test_only_provided_sources_or_new_regression_tests_can_change(self):
        files = {'mcp/job_agent/ranking.py': 'before'}
        good = {'changes': [{'path': 'mcp/job_agent/ranking.py', 'content': 'after'}]}
        self.assertEqual(fix.validate_changes(json.dumps(good), files), good['changes'])
        doc = {'path': 'docs/usage.md', 'content': 'updated guidance'}
        self.assertEqual(fix.validate_changes(json.dumps({'changes': [doc]}), {'docs/usage.md': 'old'}), [doc])
        for path in ['.github/workflows/ci.yml', 'mcp/pyproject.toml', '../outside.py',
                     'mcp/job_agent/../../outside.py', 'mcp/job_agent/unseen.py',
                     'mcp/tests/../../.github/x.py']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                fix.validate_changes(json.dumps({'changes': [{'path': path, 'content': 'x'}]}), files)
        self.assertEqual(fix.validate_changes('{"changes":[{"path":"mcp/tests/test_new_regression.py","content":"pass\\n"}]}', files)[0]['path'],
                         'mcp/tests/test_new_regression.py')

    def test_empty_duplicate_oversized_and_noop_changes_are_rejected(self):
        files = {'mcp/job_agent/ranking.py': 'before'}
        for changes in [[], [{'path': next(iter(files)), 'content': 'before'}],
                        [{'path': next(iter(files)), 'content': 'x'}] * 2,
                        [{'path': next(iter(files)), 'content': 'x' * 120001}]]:
            with self.subTest(changes=str(changes)[:40]), self.assertRaises(ValueError):
                fix.validate_changes(json.dumps({'changes': changes}), files)

    def test_ledger_rejects_forged_and_noncontiguous_rounds(self):
        reservation = dict(round=1, head='a'*40, state='reserved')
        body = fix.ledger_body(reservation)
        trusted = {'id': 1, 'user': {'login': 'github-actions[bot]'}, 'body': body}
        self.assertEqual(fix.read_ledger([trusted]), [(1, reservation)])
        self.assertEqual(fix.read_ledger([dict(trusted, user={'login': 'external'})]), [])
        with self.assertRaises(ValueError):
            fix.read_ledger([dict(trusted, body=fix.ledger_body(dict(reservation, round=2)))])
        with self.assertRaises(ValueError):
            fix.read_ledger([trusted, dict(trusted, id=2)])


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.sha, self.base = 'a'*40, 'b'*40
        self.path = 'mcp/job_agent/ranking.py'
        self.pr = dict(state='open', draft=False, author_association='OWNER', number=2,
                       title='Fix score', head={'sha': self.sha, 'ref': 'feature', 'repo': {'full_name': 'owner/repo'}},
                       base={'sha': self.base, 'ref': 'main'})
        self.comments = []
        self.calls = []
        self.ci_status = 'failure'
        self.ci_pending = False
        self.fail_model = False
        self.change_head = False
        self.ref_error = False
        self.rewind_at_publish = False
        self.output = {'changes': [{'path': self.path, 'content': 'fixed\n'}]}
        self.result([])

    def result(self, findings):
        from review_contract import result_marker
        self.comments.append(dict(id=len(self.comments)+1, user={'login': 'github-actions[bot]'},
                                  body=result_marker(self.sha, self.base, findings)))

    def api(self, url, token, body=None, **kwargs):
        self.calls.append((url, body, kwargs))
        if '/pulls/2' in url:
            return self.pr
        if '/comments?per_page' in url:
            return self.comments
        if '/ci.yml/runs?' in url:
            return {'workflow_runs': [dict(id=4, head_sha=self.sha, status='in_progress' if self.ci_pending else 'completed',
                                           conclusion=self.ci_status, path='.github/workflows/ci.yml')]}
        if '/runs/4/jobs?' in url:
            return {'jobs': [dict(id=7, conclusion='failure')]}
        if '/jobs/7/logs' in url:
            return 'Synthetic failure'
        if url == fix.review.MODEL_API:
            if self.fail_model:
                raise TimeoutError('unknown billing outcome')
            if self.change_head:
                self.pr['head']['sha'] = 'd'*40
            return {'status': 'completed', 'output': [{'type': 'message', 'content': [
                {'type': 'output_text', 'text': json.dumps(self.output)}]}]}
        if url.endswith('/graphql'):
            if self.ref_error:
                raise RuntimeError('atomic publication unavailable')
            if self.rewind_at_publish:
                self.pr['head']['sha'] = self.base
            if body['variables']['input']['expectedHeadOid'] != self.pr['head']['sha']:
                return {'errors': [{'type': 'STALE_DATA', 'message': 'head changed'}]}
            return {'data': {'createCommitOnBranch': {'commit': {'oid': 'c'*40}}}}
        if '/comments/' in url:
            comment = next(c for c in self.comments if c['id'] == int(url.rsplit('/', 1)[1]))
            comment['body'] = body['body']
            return comment
        if url.endswith('/comments'):
            comment = dict(id=len(self.comments)+1, user={'login': 'github-actions[bot]'}, body=body['body'])
            self.comments.append(comment)
            return comment
        if '/dispatches' in url:
            return {}
        raise AssertionError(url)

    def git(self, *args):
        if '--name-only' in args:
            return (self.path+'\0').encode()
        if 'merge-base' in args:
            return self.base.encode()
        if 'diff' in args:
            return b'diff --git a/mcp/job_agent/ranking.py b/mcp/job_agent/ranking.py\n+before\n'
        if 'ls-tree' in args:
            return ('100644 blob '+'e'*40+'\t'+self.path+'\0').encode()
        if 'show' in args:
            return b'before\n'
        return b''

    def controller(self):
        return fix.Controller('owner/repo', 'synthetic-token', 2, 'main', api=self.api, git=self.git,
                              model_key='synthetic-model-key', logs=lambda *args: 'Synthetic failure')

    def model_calls(self):
        return [c for c in self.calls if c[0] == fix.review.MODEL_API]

    def test_fix_reserves_before_model_then_publishes_and_explicitly_dispatches_both(self):
        self.controller().run()
        model_index = next(i for i,c in enumerate(self.calls) if c[0] == fix.review.MODEL_API)
        self.assertIn('reserved', self.calls[model_index-1][1]['body'])
        ledger = fix.read_ledger(self.comments)
        self.assertEqual(ledger[0][1]['state'], 'pushed')
        self.assertEqual(ledger[0][1]['output'], 'c'*40)
        commits = [c for c in self.calls if c[0].endswith('/graphql')]
        self.assertEqual(commits[0][1]['variables']['input']['expectedHeadOid'], self.sha)
        self.assertEqual(commits[0][1]['variables']['input']['branch'],
                         {'repositoryNameWithOwner': 'owner/repo', 'branchName': 'feature'})
        dispatches = [c for c in self.calls if '/dispatches' in c[0]]
        self.assertEqual(len(dispatches), 2)
        self.assertEqual(dispatches[0][1]['ref'], 'feature')
        self.assertEqual(dispatches[1][1], {'ref': 'main', 'inputs': {'pr_number': '2'}})

    def test_timeout_is_reserved_and_rerun_never_calls_model_again(self):
        self.fail_model = True
        with self.assertRaises(TimeoutError):
            self.controller().run()
        self.fail_model = False
        self.controller().run()
        self.assertEqual(len(self.model_calls()), 1)
        self.assertEqual(len(fix.read_ledger(self.comments)), 1)

    def test_three_attempts_persist_across_heads_and_fourth_is_stopped(self):
        for number in range(1,4):
            old = str(number)*40
            self.comments.append(dict(id=20+number, user={'login': 'github-actions[bot]'},
                body=fix.ledger_body(dict(round=number, head=old, state='pushed', output=str(number+1)*40))))
        self.controller().run()
        self.controller().run()
        self.assertEqual(self.model_calls(), [])
        self.assertEqual(len(fix.read_ledger(self.comments)), 3)
        stopped = [c for c in self.comments if 'three-round limit' in c['body']]
        self.assertEqual(len(stopped), 1)

    def test_pending_ci_missing_review_and_external_pr_do_not_reserve(self):
        self.ci_pending = True
        self.controller().run()
        self.ci_pending = False
        self.comments.clear()
        self.controller().run()
        self.result([])
        self.pr['head']['repo']['full_name'] = 'external/fork'
        self.controller().run()
        self.assertEqual(self.model_calls(), [])
        self.assertEqual(fix.read_ledger(self.comments), [])

    def test_linear_created_same_repository_pr_enters_the_existing_pipeline(self):
        self.pr['author_association'] = 'NONE'
        self.pr['user'] = {'login': 'linear-code[bot]', 'type': 'Bot'}
        self.controller().run()
        self.assertEqual(len(self.model_calls()), 1)

    def test_clean_head_is_verified_without_repair(self):
        self.ci_status = 'success'
        self.controller().run()
        self.assertEqual(self.model_calls(), [])
        self.assertEqual(fix.read_ledger(self.comments), [])
        self.assertTrue(any('verified' in c['body'] for c in self.comments))

    def test_approval_blocked_duplicate_does_not_mask_dispatched_ci(self):
        original = self.api
        for status, conclusion in [('in_progress', None), ('completed', 'success'), ('completed', 'failure')]:
            with self.subTest(status=status, conclusion=conclusion):
                def api(url, token, body=None, **kwargs):
                    if '/ci.yml/runs?' in url:
                        return {'workflow_runs': [
                            dict(id=4, head_sha=self.sha, path='.github/workflows/ci.yml',
                                 event='workflow_dispatch', status=status, conclusion=conclusion),
                            dict(id=5, head_sha=self.sha, path='.github/workflows/ci.yml',
                                 event='pull_request', status='completed', conclusion='action_required')]}
                    return original(url, token, body, **kwargs)
                controller = self.controller(); controller.api = api
                chosen = controller.latest_ci(self.sha)
                self.assertEqual(chosen['id'], 4)
                self.assertEqual(chosen['conclusion'], conclusion)

    def test_approval_required_without_an_executed_alternative_never_passes(self):
        self.ci_status = 'action_required'
        self.controller().run()
        self.assertEqual(self.model_calls(), [])
        self.assertTrue(any('stopped' in c['body'] for c in self.comments))

    def test_important_finding_repairs_with_green_ci_but_nit_does_not(self):
        finding = dict(priority=3, path=self.path, line=1, title='Optional nit', detail='Optional only')
        self.ci_status = 'success'
        self.result([finding])
        self.controller().run()
        self.assertEqual(self.model_calls(), [])
        finding['priority'] = 2
        for category in ('nit', 'pre_existing'):
            self.result([dict(finding, category=category)])
            self.controller().run()
            self.assertEqual(self.model_calls(), [])
        self.result([finding])
        self.controller().run()
        self.assertEqual(len(self.model_calls()), 1)

    def test_bad_proposal_is_reserved_and_never_committed(self):
        self.output = {'changes': [{'path': '.github/workflows/ci.yml', 'content': 'unsafe'}]}
        with self.assertRaises(ValueError):
            self.controller().run()
        self.controller().run()
        self.assertEqual(len(self.model_calls()), 1)
        self.assertFalse(any(c[0].endswith('/graphql') for c in self.calls))

    def test_new_regression_path_cannot_overwrite_an_unseen_existing_test(self):
        self.output = {'changes': [{'path': 'mcp/tests/test_existing_regression.py', 'content': 'replacement'}]}
        with self.assertRaises(ValueError):
            self.controller().run()
        self.assertFalse(any(c[0].endswith('/graphql') for c in self.calls))

    def test_incomplete_older_attempt_blocks_a_new_head(self):
        self.comments.append(dict(id=20, user={'login': 'github-actions[bot]'},
            body=fix.ledger_body(dict(round=1, head='d'*40, state='reserved'))))
        self.controller().run()
        self.assertEqual(self.model_calls(), [])
        self.assertTrue(any('incomplete' in c['body'] for c in self.comments))

    def test_automation_changes_and_stale_base_review_do_not_start_fix(self):
        self.path = '.github/workflows/ci.yml'
        self.controller().run()
        self.assertEqual(self.model_calls(), [])
        self.path = 'mcp/job_agent/ranking.py'
        self.pr['base']['sha'] = 'd'*40
        self.controller().run()
        self.assertEqual(self.model_calls(), [])

    def test_request_never_contains_transport_credentials_or_model_tools(self):
        self.controller().run()
        request = self.model_calls()[0][1]
        self.assertNotIn('synthetic-token', json.dumps(request))
        self.assertNotIn('synthetic-model-key', json.dumps(request))
        self.assertNotIn('tools', request)

    def test_failed_ci_dispatch_is_visible_and_does_not_replay_model(self):
        original = self.api
        def fail_dispatch(url, *args, **kwargs):
            if '/dispatches' in url:
                raise RuntimeError('dispatch unavailable')
            return original(url, *args, **kwargs)
        controller = self.controller()
        controller.api = fail_dispatch
        with self.assertRaises(RuntimeError):
            controller.run()
        self.controller().run()
        self.assertEqual(len(self.model_calls()), 1)
        self.assertEqual(fix.read_ledger(self.comments)[0][1]['state'], 'pushed')

    def test_head_changes_during_model_never_publish(self):
        self.change_head = True
        with self.assertRaises(ValueError):
            self.controller().run()
        self.assertFalse(any(c[0].endswith('/graphql') for c in self.calls))

    def test_atomic_publication_failure_never_dispatches_or_retries(self):
        self.ref_error = True
        with self.assertRaises(RuntimeError):
            self.controller().run()
        self.controller().run()
        self.assertEqual(len(self.model_calls()), 1)
        self.assertFalse(any('/dispatches' in c[0] for c in self.calls))

    def test_concurrent_owner_rewind_is_not_restored_by_repair_publication(self):
        self.rewind_at_publish = True
        with self.assertRaises(ValueError):
            self.controller().run()
        self.assertEqual(self.pr['head']['sha'], self.base)
        self.assertFalse(any('/dispatches' in c[0] for c in self.calls))


class RoutingAndLogTests(unittest.TestCase):
    def test_ci_route_uses_current_api_head_and_ignores_stale_runs(self):
        event = {'repository': {'default_branch': 'main'}, 'workflow_run': {
            'path': '.github/workflows/ci.yml', 'repository': {'full_name': 'owner/repo'},
            'event': 'workflow_dispatch', 'head_branch': 'feature', 'head_sha': 'a'*40}}
        pr = {'number': 2, 'head': {'sha': 'a'*40, 'repo': {'full_name': 'owner/repo'}}}
        calls = []
        def api(url, token, body=None, **kwargs):
            calls.append((url, body))
            return [pr] if '/pulls?' in url else {}
        with patch.object(fix.review, 'http_json', side_effect=api):
            fix.route_ci(event, 'owner/repo', 'synthetic')
            self.assertEqual(calls[-1][1], {'ref': 'main', 'inputs': {'pr_number': '2'}})
            calls.clear()
            pr['head']['sha'] = 'b'*40
            fix.route_ci(event, 'owner/repo', 'synthetic')
            self.assertEqual(len(calls), 1)
            calls.clear()
            event['workflow_run']['path'] = '.github/workflows/other.yml'
            fix.route_ci(event, 'owner/repo', 'synthetic')
            self.assertEqual(calls, [])

    def test_signed_storage_request_never_receives_github_authorization(self):
        import urllib.error
        error = urllib.error.HTTPError('https://api.github.com/log', 302, 'redirect',
                                       {'Location': 'https://storage.example/signed'}, None)
        opener = MagicMock()
        opener.open.side_effect = error
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'synthetic log'
        with patch.object(fix.urllib.request, 'build_opener', return_value=opener), \
                patch.object(fix.urllib.request, 'urlopen', return_value=response) as storage:
            self.assertEqual(fix.job_log('https://api.github.com/log', 'synthetic-token'), 'synthetic log')
            self.assertEqual(opener.open.call_args.args[0].get_header('Authorization'), 'Bearer synthetic-token')
            self.assertEqual(storage.call_args.args, ('https://storage.example/signed',))
            self.assertNotIn('headers', storage.call_args.kwargs)


if __name__ == '__main__':
    unittest.main()
