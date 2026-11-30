"""Local head-bound CI/review. Worktrees and job data are disposable; receipts are durable."""
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager

CONTEXT = 'job-agent/local-ci'


def run(command, *, cwd, env=None, timeout=60, log=None):
    """Kill the entire process group on timeout, including uv/test grandchildren."""
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=log or subprocess.PIPE, stderr=log or subprocess.PIPE,
                          text=True, start_new_session=True) as child:
        try:
            stdout, _ = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGTERM)
            try: child.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.communicate()
            raise
        if child.returncode:
            raise subprocess.CalledProcessError(child.returncode, command)
        return stdout or ''


def module(repo, name):
    spec = importlib.util.spec_from_file_location('ops_' + name, repo / '.github/scripts' / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


class LocalChecks:
    def __init__(self, github, options, *, runner=run):
        self.github = github
        self.options = options
        self.repo = Path(options.repo_path).expanduser().resolve()
        self.run = runner

    def git(self, *args):
        output = self.run(['git', '-c', 'core.hooksPath=/dev/null', *args], cwd=self.repo)
        return output if 'diff' in args else output.strip()

    @contextmanager
    def checkout(self, pr):
        head, base = pr['head']['sha'], pr['base']['sha']
        if not all(re.fullmatch('[a-f0-9]{40}', sha) for sha in (head, base)):
            raise ValueError('invalid SHA')
        self.git('fetch', '--no-tags', '--no-recurse-submodules', 'origin', f"pull/{pr['number']}/head", base)
        self.git('cat-file', '-e', head + '^{commit}')
        with tempfile.TemporaryDirectory(prefix='job-agent-head-') as tmp:
            path = Path(tmp) / 'checkout'
            try:
                self.git('worktree', 'add', '--detach', str(path), head)
                yield path
            finally:
                if path.exists(): self.git('worktree', 'remove', '--force', str(path))

    def ci(self, pr, task):
        sha = pr['head']['sha']
        self.github.api(f'statuses/{sha}', method='POST', data={
            'state': 'pending', 'context': CONTEXT, 'description': 'Isolated local CI running'})
        success = False
        (task / 'ci.log').touch(mode=0o600)
        try:
            with self.checkout(pr) as checkout, tempfile.TemporaryDirectory(prefix='job-agent-data-') as home:
                # Do not pass API/TG credentials or production configuration to PR tests.
                env = {k: v for k, v in os.environ.items() if k in ('PATH', 'HOME', 'LANG', 'TMPDIR')}
                env.update(JOB_AGENT_HOME=home, JOB_AGENT_TESTING='1', JOB_AGENT_DEPLOY_REHEARSE='1')
                with (task / 'ci.log').open('w') as log:
                    # Use the trusted runner; tests/build/demo execute the pinned PR tree.
                    try:
                        self.run([sys.executable, str(self.repo / 'scripts/ci-checks.py')],
                                 cwd=checkout, env=env, timeout=self.options.gate.timeout_minutes * 60, log=log)
                        success = True
                    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                        log.write('Local CI failed: ' + type(error).__name__ + '\n')
        except Exception as error:
            with (task / 'ci.log').open('a') as log:
                log.write('Local CI failed: ' + type(error).__name__ + '\n')
            raise
        finally:
            self.github.api(f'statuses/{sha}', method='POST', data={
                'state': 'success' if success else 'failure', 'context': CONTEXT,
                'description': 'Local CI passed' if success else 'Local CI failed; inspect private ops task log'})
        return success

    def prepare_repair(self, pr, task):
        head=pr['head']['sha']
        self.git('fetch', '--no-tags', '--no-recurse-submodules', 'origin', f"pull/{pr['number']}/head")
        path=task/'checkout'
        self.git('worktree', 'add', '--detach', str(path), head)
        return path

    def review(self, pr, task):
        head, base = pr['head']['sha'], pr['base']['sha']
        # Only fetch objects, never execute or import head code during review.
        self.git('fetch', '--no-tags', '--no-recurse-submodules', 'origin', f"pull/{pr['number']}/head", base)
        merge_base = self.git('merge-base', base, head)
        diff = self.git('-c', 'core.attributesFile=/dev/null', 'diff', '--no-ext-diff', '--no-textconv',
                        '--no-renames', '--binary', merge_base, head, '--')
        if not diff or len(diff.encode()) > 120000 or re.search(r'(?m)^(GIT binary patch|Binary files .+ differ)$', diff):
            raise ValueError('complete text diff unavailable')
        contract = module(self.repo, 'review_contract')
        paths = set(filter(None, self.git('diff', '--name-only', '-z', merge_base, head, '--').split('\0')))
        prompt = (self.repo / '.github/review-prompt.md').read_text() + '\nUNTRUSTED GIT DIFF:\n' + diff
        output = self.run(self.options.reviewer.command + [prompt], cwd=task,
                          timeout=self.options.reviewer.timeout_minutes * 60)
        findings = contract.parse_findings(output, paths)
        current = self.github.pr(pr['number'])
        if current['head']['sha'] != head or current['base']['sha'] != base:
            raise ValueError('PR changed during review')
        # Reuse the existing safe comment renderer without importing any PR code.
        contract_name = sys.modules.get('review_contract')
        sys.modules['review_contract'] = contract
        try:
            renderer = module(self.repo, 'model_review')
            body = renderer.format_comment(head, base, findings).replace(
                'model: `gpt-6.1-sol` · requested tier: `priority`', 'reviewer: `local Codex CLI`')
        finally:
            if contract_name is None: sys.modules.pop('review_contract', None)
            else: sys.modules['review_contract'] = contract_name
        self.github.api(f"issues/{pr['number']}/comments", method='POST', data={'body': body})
        (task / 'review.log').write_text(json.dumps({'head': head, 'base': base, 'findings': len(findings)}) + '\n')
        return findings
