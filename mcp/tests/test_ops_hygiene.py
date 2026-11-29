"""Ops command boundaries and public export run with fixture repositories only."""
import fcntl
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT/'scripts'/filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OpsTests(unittest.TestCase):
    def test_legacy_deploy_commands_refuse_without_subprocess_side_effects(self):
        for filename in ('install-daily.py', 'install-monitor.py'):
            module = load(filename, filename)
            with patch.object(module.subprocess, 'run') as run, patch.object(sys, 'argv', [filename]):
                with self.assertRaises(SystemExit) as error: module.main()
                self.assertIn('deploy.py', str(error.exception))
                run.assert_not_called()

    def test_wait_for_daily_is_read_only_bounded_and_does_not_kill_service(self):
        deploy = load('ops_deploy', 'deploy.py')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            deploy.wait_for_daily(home, .1)
            self.assertEqual(list(home.iterdir()), [])
            lock = home/'daily.lock'
            lock.write_bytes(b'keep')
            with lock.open('rb') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(RuntimeError, 'daily'):
                    deploy.wait_for_daily(home, .01)
                with patch.object(deploy.time, 'sleep', side_effect=lambda _: fcntl.flock(held, fcntl.LOCK_UN)):
                    deploy.wait_for_daily(home, 1)
            self.assertEqual(lock.read_bytes(), b'keep')

    def test_root_handoff_files_are_ignored_without_ignoring_source_docs(self):
        if not shutil.which('git') or subprocess.run(
                ['git', '-C', str(ROOT), 'rev-parse', '--git-dir'],
                capture_output=True).returncode:
            self.skipTest('Source archive has no Git metadata for ignore-rule checks')
        for name in ('result.md', 'result-2026.md', 'result-before-old.md', 'DONE', 'shots/test.png'):
            run = subprocess.run(['git', '-C', str(ROOT), 'check-ignore', '--no-index', name], capture_output=True)
            self.assertEqual(run.returncode, 0, name)
        for name in ('README.md', 'docs/settings.md', 'docs/deploy.md', 'config.example.yaml'):
            run = subprocess.run(['git', '-C', str(ROOT), 'check-ignore', '--no-index', name], capture_output=True)
            self.assertEqual(run.returncode, 1, name)

    def test_readme_quick_start_does_not_imply_a_paid_api(self):
        readme = (ROOT/'README.md').read_text(encoding='utf-8')
        chinese = (ROOT/'README.zh-CN.md').read_text(encoding='utf-8')
        self.assertNotIn('They use synthetic data, no browser, paid API or notifications.', readme)
        self.assertIn('These commands use synthetic data. They do not start a browser, call a paid API, or send notifications.', readme)
        self.assertIn('不调用付费 API', chinese)
        self.assertIn('https://lite.ego.app/', readme)
        self.assertIn('https://lite.ego.app/', chinese)
        self.assertIn('docs/en/usage.md#register-with-codex--claude-code', readme)
        self.assertNotIn('docs/usage.md#注册到', readme)
        usage = (ROOT/'docs/en/usage.md').read_text(encoding='utf-8')
        self.assertIn('## Register with Codex / Claude Code', usage)

    def test_public_tree_has_no_private_ticket_ids(self):
        ticket = re.compile('(?:' + '#' + r'\d+|BTY-' + r'\d+)\b')
        skip = {'.git', '.venv', '__pycache__'}
        # Mirrors scripts/job-agent-sync-public.sh: private-only paths never ship.
        private = ('docs/superpowers/', 'docs/tasks/', 'docs/migrations/', 'shots/', 'result',
                   'scripts/job-agent-sync-public.sh', 'mcp/tests/test_public_export.py')
        bad = []
        for path in ROOT.rglob('*'):
            if not path.is_file() or any(part in skip for part in path.parts):
                continue
            if path.relative_to(ROOT).as_posix().startswith(private):
                continue
            if path.suffix.lower() not in {'.md', '.py', '.yaml', '.yml', '.txt', '.sh'}:
                continue
            for number, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
                if ticket.search(line):
                    bad.append(f'{path.relative_to(ROOT)}:{number}:{line.strip()}')
        self.assertEqual(bad, [])
