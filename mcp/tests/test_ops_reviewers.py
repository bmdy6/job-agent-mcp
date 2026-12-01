"""Named model invocations and read-time legacy policy migration."""
import unittest
from pathlib import Path
from job_agent.config import Settings


class ReviewerConfigTests(unittest.TestCase):
    def test_defaults_and_legacy_migration(self):
        ops = Settings().ops
        self.assertEqual([r.lane for r in ops.reviewers if r.enabled], ['general', 'security'])
        ops = Settings(ops={'reviewer': {'command': ['old'], 'login': 'owner'},
                            'cross_reviewer': {'enabled': True, 'command': ['ask'], 'model': 'old-model'}}).ops
        self.assertEqual(ops.review_login, 'owner')
        self.assertEqual([r.command for r in ops.reviewers[:2]], [['old'], ['old']])
        self.assertEqual(ops.reviewers[2].model_arg, 'env:AGY_ASK_MODEL')
        self.assertNotIn('reviewer', ops.model_dump())
        self.assertNotIn('cross_reviewer', ops.model_dump())

    def test_fixer_models_and_invalid_configuration(self):
        ops = Settings(ops={'fixer': {'model': 'small'}, 'deep_fixer': {'model': 'large'}}).ops
        self.assertEqual(ops.fixer.model, 'small')
        self.assertEqual(ops.deep_fixer.model, 'large')
        for entry in ({'name': '../bad'}, {'name': 'x', 'model_arg': 'env:BAD=VALUE'},
                      {'name': 'x', 'model_arg': ['-m']}, {'name': 'x', 'command': []}):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                Settings(ops={'reviewers': [entry]})
        with self.assertRaises(ValueError):
            Settings(ops={'reviewers': [{'name': 'same'}, {'name': 'same'}]})


class SettingsMigrationTests(unittest.TestCase):
    def test_show_and_protected_list_replacement(self):
        import os
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from job_agent.service.settings import get_settings, update_settings
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp, JOB_AGENT_TESTING='1'):
            source = Path(tmp) / 'config.yaml'
            source.write_text('ops:\n  reviewer:\n    command: [old]\n    login: owner\n')
            shown = get_settings('ops')['settings']
            self.assertNotIn('reviewer', shown)
            self.assertEqual(shown['review_login'], 'owner')
            self.assertEqual(shown['reviewers'][0]['command'], ['old'])
            replacement = [dict(name='gemini', lane='cross', command=['ask'],
                                model='another-model', model_arg='env:AGY_ASK_MODEL', prompt_mode='dir_arg')]
            preview = update_settings({'ops.reviewers': replacement})
            self.assertFalse(preview['applied'])
            self.assertNotIn('another-model', source.read_text())
            self.assertTrue(update_settings({'ops.reviewers': replacement}, confirm=True)['applied'])
            self.assertEqual(get_settings('ops.reviewers')['settings'][0]['model'], 'another-model')
            # A later unrelated write cannot resurrect the legacy list.
            update_settings({'ops.auto_merge': False}, confirm=True)
            self.assertEqual(len(get_settings('ops.reviewers')['settings']), 1)
            self.assertEqual(get_settings('ops.review_login')['settings'], 'owner')


class InvocationTests(unittest.TestCase):
    def test_real_substitute_argv_env_and_fixer_models(self):
        import json
        import os
        from pathlib import Path
        import subprocess
        import sys
        import tempfile
        from unittest.mock import patch
        from job_agent.config.ops import Reviewer, Fixer
        from job_agent.ops.invocation import invocation, fixer_command
        from job_agent.ops.local import run
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, AGY_ASK_MODEL='inherited'):
            script = Path(tmp) / 'fake.py'
            script.write_text('import json,os,sys\nprint(json.dumps([sys.argv[1:],os.getenv("AGY_ASK_MODEL"),os.getenv("GROK_ASK_MODEL")]))\n')
            for model_arg in (['-m', '{model}'], 'env:AGY_ASK_MODEL', 'env:GROK_ASK_MODEL'):
                for mode in ('arg', 'dir_arg'):
                    r = Reviewer(name='fake', command=[sys.executable, str(script)], model='new; literal',
                                 model_arg=model_arg, prompt_mode=mode)
                    command, env = invocation(r)
                    command += ([tmp] if mode == 'dir_arg' else []) + ['prompt literal $HOME']
                    args, agy, grok = json.loads(run(command, cwd=tmp, env=env))
                    self.assertEqual(args[-1], 'prompt literal $HOME')
                    if mode == 'dir_arg': self.assertEqual(args[-2], tmp)
                    if isinstance(model_arg, list): self.assertEqual(args[:2], ['-m', 'new; literal'])
                    elif model_arg.endswith('AGY_ASK_MODEL'): self.assertEqual(agy, 'new; literal')
                    else: self.assertEqual(grok, 'new; literal')
            for model_arg in (['-m', '{model}'], 'env:AGY_ASK_MODEL'):
                for field in ('fixer', 'deep_fixer'):
                    o = getattr(Settings(ops={field: dict(command=[sys.executable, str(script)],
                                   model='fix-model', model_arg=model_arg)}).ops, field)
                    args, agy, _ = json.loads(subprocess.check_output(fixer_command(o), text=True))
                    self.assertEqual(args if isinstance(model_arg, list) else agy,
                                     ['-m', 'fix-model'] if isinstance(model_arg, list) else 'fix-model')
            r = Fixer(command=[sys.executable, str(script)], model='', model_arg='env:AGY_ASK_MODEL')
            command, env = invocation(r)
            self.assertEqual(command, r.command)
            self.assertEqual(env['AGY_ASK_MODEL'], 'inherited')


class NamedControllerTests(unittest.TestCase):
    from test_ops_local import LocalOpsTests
    setUp = LocalOpsTests.setUp

    def configure(self, required=False):
        from job_agent.config.ops import Reviewer
        self.config.ops.reviewers.extend([
            Reviewer(name='gemini', lane='cross', command=['fake-gemini']),
            Reviewer(name='grok', lane='cross', command=['fake-grok'], required=required)])
        self.comments = []
        def api(path, **kw):
            if kw.get('method') == 'POST':
                self.comments.append({'body': kw['data']['body'], 'user': {'login': 'owner'}})
                return {}
            return self.comments
        self.gh.api.side_effect = api
        def review(pr, task, *, reviewer):
            from job_agent.ops.review import marker, policy_id
            if reviewer.name == 'grok': raise TimeoutError('untrusted failure text')
            api('comments', method='POST', data={'body': marker(pr['head']['sha'], pr['base']['sha'],
                reviewer.lane, policy_id(self.config.ops, reviewer), [], reviewer=reviewer.name)})
        self.local.review.side_effect = review
        e = list(self.gh.evidence.return_value)
        e[2] = self.comments
        self.gh.evidence.return_value = e

    def test_optional_skip_and_independent_receipts_and_invalidation(self):
        from test_auto_ops import AT
        from job_agent.ops.review import receipt
        self.configure()
        self.c.poll_prs(AT)
        self.assertEqual(self.local.review.call_count, 4)
        records = [receipt(c['body']) for c in self.comments]
        self.assertEqual({r['reviewer'] for r in records}, {'general', 'security', 'gemini', 'grok'})
        self.assertEqual(records[-1]['status'], 'skipped')
        self.assertEqual(self.c.current_gate(self.pr), (True, 'ready'))
        self.c.poll_prs(AT+1)
        self.assertEqual(self.local.review.call_count, 4)
        self.assertEqual(self.c.data['local_prs']['17']['last_success_at'], AT)
        for attr, value in [('model', 'other-model'), ('command', ['other-command'])]:
            setattr(next(r for r in self.config.ops.reviewers if r.name == 'gemini'), attr, value)
            self.assertFalse(self.c.current_gate(self.pr)[0])
            self.c.poll_prs(AT+2)
            self.assertEqual(self.local.review.call_args.kwargs['reviewer'].name, 'gemini')
            self.assertTrue(self.c.current_gate(self.pr)[0])
        self.assertEqual(self.local.review.call_count, 6)
        self.gh.merge.assert_not_called()

    def test_required_failure_blocks_and_optional_important_blocks(self):
        from test_auto_ops import AT, SHA, BASE
        from job_agent.ops.review import marker, policy_id
        self.configure(required=True)
        self.c.poll_prs(AT)
        self.assertEqual(self.c.data['local_prs']['17']['grok_review'], 'failed')
        self.assertFalse(self.c.current_gate(self.pr)[0])
        r = self.config.ops.reviewers[-1]
        r.required = False
        bad = dict(priority=2, path=self.gh.evidence.return_value[0][0]['filename'], line=1,
                   title='bug', detail='unresolved important')
        self.comments.append({'body': marker(SHA, BASE, r.lane, policy_id(self.config.ops, r),
                                            [bad], reviewer=r.name), 'user': {'login': 'owner'}})
        self.c.poll_prs(AT+1)
        self.assertEqual(self.c.data['local_prs']['17']['grok_review'], 'skipped')
        self.assertEqual(self.c.current_gate(self.pr), (False, 'blocking_grok_review'))

    def test_controller_with_real_substitute_commands(self):
        import json
        import sys
        from job_agent.ops.local import LocalChecks, run
        from test_auto_ops import AT, BASE
        self.configure()
        script = self.home / 'review.py'
        script.write_text('''import json,os,pathlib,sys
name = sys.argv[1]
assert sys.stdin.read() == ''
assert 'UNTRUSTED GIT DIFF' in sys.argv[-1]
if name == 'general': assert sys.argv[2:4] == ['-m', 'configured-model']
if name == 'gemini':
    assert os.environ['AGY_ASK_MODEL'] == 'configured-model'
    assert pathlib.Path(sys.argv[-2]).is_dir()
if name == 'grok':
    assert os.environ['GROK_ASK_MODEL'] == 'configured-model'
    assert pathlib.Path(sys.argv[-2]).is_dir()
    sys.exit(2)
print(json.dumps({'findings': []}))
''')
        for r in self.config.ops.reviewers:
            r.command = [sys.executable, str(script), r.name]
            r.model = 'configured-model'
            if r.lane == 'cross':
                r.prompt_mode = 'dir_arg'
                r.model_arg = 'env:GROK_ASK_MODEL' if r.name == 'grok' else 'env:AGY_ASK_MODEL'
        def runner(command, **kw):
            if command[0] == 'git':
                if '--name-only' in command: return 'example.py\0'
                if 'diff' in command: return 'diff --git a/example.py b/example.py\n+pass\n'
                if 'merge-base' in command: return BASE
                return ''
            return run(command, **kw)
        checks = LocalChecks(self.gh, self.config.ops, runner=runner)
        checks.ci = self.local.ci
        self.c.local_checks = checks
        self.c.poll_prs(AT)
        self.assertEqual(self.c.current_gate(self.pr), (True, 'ready'))
        task = Path(self.c.data['local_prs']['17']['task'])
        log = task / 'grok-review.log'
        self.assertEqual(json.loads(log.read_text())['status'], 'skipped')
        # The same real exit failure becomes blocking when required changes.
        self.config.ops.reviewers[-1].required = True
        self.c.poll_prs(AT+1)
        self.assertFalse(self.c.current_gate(self.pr)[0])
        self.assertEqual(self.c.data['local_prs']['17']['grok_review'], 'failed')

    def test_optional_cannot_skip_known_important_publication_failure(self):
        from job_agent.ops.review import BlockingFindingsError
        from test_auto_ops import AT
        self.configure()
        original = self.local.review.side_effect
        def review(pr, task, *, reviewer):
            if reviewer.name == 'grok': raise BlockingFindingsError('important result not published')
            return original(pr, task, reviewer=reviewer)
        self.local.review.side_effect = review
        self.c.poll_prs(AT)
        self.assertEqual(self.c.data['local_prs']['17']['grok_review'], 'failed')
        self.assertFalse(self.c.current_gate(self.pr)[0])

    def test_optional_valid_important_survives_combination_and_resolution_errors(self):
        import json
        from job_agent.ops.local import LocalChecks
        from job_agent.ops.review import marker, policy_id
        from test_auto_ops import AT, BASE
        self.configure()
        r = self.config.ops.reviewers[-1]
        for kind in ('combined_limit', 'resolution_scope'):
            with self.subTest(kind=kind):
                self.comments.clear()
                self.c.data['local_prs'] = {}
                prior = [dict(priority=3, category='nit', path='example.py', line=i+1,
                              title=f'old nit {i}', detail='nonblocking old finding') for i in range(30)]
                self.comments.append({'body': marker('e'*40, BASE, r.lane, policy_id(self.config.ops, r),
                    prior, reviewer=r.name), 'user': {'login': 'owner'}})
                new = dict(priority=2, category='important', path='example.py', line=1,
                           title='new blocker', detail='must never disappear on a later validation error')
                payload = {'findings': [new]}
                if kind == 'resolution_scope': payload['resolved'] = ['0'*64]
                for entry in self.config.ops.reviewers: entry.command = [entry.name]
                # Refresh prior policy after command selection.
                self.comments[0]['body'] = marker('e'*40, BASE, r.lane, policy_id(self.config.ops, r), prior, reviewer=r.name)
                def runner(command, **kw):
                    if command[0] == 'git':
                        if '--name-only' in command: return 'example.py\0'
                        if 'diff' in command: return 'diff --git a/example.py b/example.py\n+pass\n'
                        if 'merge-base' in command: return BASE
                        return ''
                    return json.dumps(payload if command[0] == 'grok' else {'findings': []})
                checks = LocalChecks(self.gh, self.config.ops, runner=runner)
                checks.ci = self.local.ci
                self.c.local_checks = checks
                self.c.poll_prs(AT)
                self.assertEqual(self.c.data['local_prs']['17']['grok_review'], 'failed')
                self.assertFalse(self.c.current_gate(self.pr)[0])
