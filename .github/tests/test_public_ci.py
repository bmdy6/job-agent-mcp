"""Negative regressions for public CI checks and their required gate wiring."""
import ast
import importlib.util
from pathlib import Path
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT/path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


docs = load('docs_check', '.github/scripts/check_docs.py')
ci = load('ci_checks', 'scripts/ci-checks.py')


class PublicCITests(unittest.TestCase):
    def test_broken_anchor_and_missing_file_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'index.md'
            target = root/'target.md'
            target.write_text('# Heading & `code`\n# Heading & `code`\n## 中文 标题\n')
            source.write_text('[ok](target.md#heading--code-1) [ok](target.md#中文-标题)')
            self.assertEqual(docs.check(root, [source]), [])
            source.write_text('[bad](target.md#absent) [bad](missing.md)')
            self.assertEqual(len(docs.check(root, [source])), 2)

    def test_remote_links_and_fenced_examples_are_not_local_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)/'index.md'
            source.write_text('[remote](https://example.invalid/#unknown)\n```md\n[x](absent.md)\n```')
            self.assertEqual(docs.check(Path(tmp), [source]), [])

    def test_documented_commands_are_required_and_executed_verbatim(self):
        text = (ROOT/'docs/en/offline.md').read_text()
        code = ci.offline_blocks(ROOT)
        self.assertIn('job-agent collect --once --dry-run --platform boss', code)
        self.assertIn('job-agent dashboard --out', code)
        self.assertIn("with Store() as store:", code)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'docs/en').mkdir(parents=True)
            (root/'docs/en/offline.md').write_text(text.replace('<!-- ci-offline -->', '', 1))
            with self.assertRaises(ValueError):
                ci.offline_blocks(root)

    def test_required_gate_keeps_matrix_and_deterministic_contract_suites(self):
        # PyYAML treats the YAML 1.1 key 'on' as boolean; jobs is unaffected.
        jobs = yaml.safe_load((ROOT/'.github/workflows/ci.yml').read_text())['jobs']
        self.assertEqual(jobs['gate']['needs'], ['offline', 'lint'])
        gate = jobs['gate']['steps'][0]['run']
        self.assertIn('test "$OFFLINE_RESULT" = success', gate)
        self.assertIn('test "$LINT_RESULT" = success', gate)
        matrix = jobs['offline']['strategy']['matrix']['include']
        for pair in [('ubuntu-latest','3.10'), ('macos-latest','3.13'), ('ubuntu-latest','3.14')]:
            self.assertIn(dict(zip(('os','python'), pair)), matrix)
        commands = ci.commands(ROOT, Path('scratch'))
        for script in ('check_docs.py', 'check_public_hygiene.py'):
            self.assertTrue(any(any(arg.endswith(script) for arg in cmd) for cmd in commands))
        self.assertTrue(any('mcp/tests' in cmd for cmd in commands))
        # These public suites contain the approval/TTL, budget and actual process-death tests.
        for name in ('test_integration_service.py', 'test_config_llm.py',
                     'test_engine.py', 'test_public_recovery.py'):
            self.assertTrue((ROOT/'mcp/tests'/name).is_file(), name)

    def test_existing_leaf_protocols_do_not_import_application_or_storage(self):
        # Extend alongside I08-I12 as those modules land; no speculative module names.
        for name in ('engine/models.py', 'engine/store.py', 'engine/adapters.py',
                     'engine/preflight.py', 'browser/base.py'):
            tree = ast.parse((ROOT/'mcp/job_agent'/name).read_text())
            imports = []
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    imports.append(node.module or '')
                elif isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
            self.assertFalse(any(module == banned or module.startswith(banned + '.')
                for module in imports for banned in ('job_agent.service', 'job_agent.store',
                    'sqlite3', 'httpx', 'requests')), name)
