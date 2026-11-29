import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('hygiene', Path(__file__).parents[1] / 'scripts/check_public_hygiene.py')
hygiene = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hygiene)

class HygieneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)

    def track(self, name, text='synthetic fixture'):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', '--', name], check=True)

    def test_clean_synthetic_examples_and_untracked_state(self):
        self.track('config.example.yaml', 'key_source: env\n')
        self.track('mcp/tests/fixtures/fake.json', '{"name":"Demo company"}')
        self.track('docs/example.md', 'Set OPENAI_API_KEY; use /home/example/project or ~/project.')
        (self.root / 'private.sqlite3').write_text('not tracked')
        self.assertEqual(hygiene.inspect_repository(self.root), [])

    def test_production_artifacts_fail_even_when_force_added(self):
        for name in ('.job-agent/config.yaml', 'nested/jobs.sqlite3', 'data/jobs.json',
                     'result-check.md', 'nested/result1.md', 'resume.pdf', 'config.yaml', '.env'):
            self.track(name)
        self.assertEqual(len(hygiene.inspect_repository(self.root)), 8)

    def test_personal_paths_and_obvious_keys_fail_without_echoing_content(self):
        private_path = '/' + 'Users/alice/private/resume.pdf'
        secret = 'sk-' + 'A' * 30
        self.track('docs/leak.md', private_path + '\n' + secret)
        errors = hygiene.inspect_repository(self.root)
        self.assertTrue(errors)
        self.assertNotIn(secret, str(errors))
        self.assertNotIn(private_path, str(errors))

    def test_synthetic_fixture_does_not_exempt_real_looking_secret(self):
        self.track('mcp/tests/fixtures/fake.json', 'sk-' + 'B' * 30)
        self.assertTrue(hygiene.inspect_repository(self.root))
