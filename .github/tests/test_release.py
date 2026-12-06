"""Release identity and artifact tampering fail before publishing."""
import importlib.util
import io
import tarfile
from pathlib import Path
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('release', ROOT / 'scripts/release-check.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def test_build_sidecars_are_not_release_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name in ('.gitignore', 'package.whl', 'package.tar.gz'):
                (directory / name).touch()
            self.assertEqual([p.name for p in release.artifacts_in(directory)],
                             ['package.tar.gz', 'package.whl'])

    def test_artifact_metadata_and_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'job_agent_mcp-0.2.0-py3-none-any.whl'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('job_agent_mcp-0.2.0.dist-info/METADATA',
                                 'Name: job-agent-mcp\nVersion: 0.2.0\n')
            digest = release.artifact_hash(path, '0.2.0')
            self.assertEqual(len(digest), 64)
            with self.assertRaises(ValueError):
                release.artifact_hash(path, '0.3.0')
            with path.open('ab') as stream:
                stream.write(b'changed')
            self.assertNotEqual(release.artifact_hash(path, '0.2.0'), digest)

    def test_sdist_identity_and_missing_metadata_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'package.tar.gz'
            for body in (b'Name: job-agent-mcp\nVersion: 0.2.0\n',
                         b'Name: other-project\nVersion: 0.2.0\n'):
                with tarfile.open(path, 'w:gz') as archive:
                    info = tarfile.TarInfo('package/PKG-INFO')
                    info.size = len(body)
                    archive.addfile(info, io.BytesIO(body))
                if b'other-project' in body:
                    with self.assertRaises(ValueError):
                        release.artifact_hash(path, '0.2.0')
                else:
                    self.assertEqual(len(release.artifact_hash(path, '0.2.0')), 64)
            with tarfile.open(path, 'w:gz'):
                pass
            with self.assertRaises(ValueError):
                release.artifact_hash(path, '0.2.0')

    def test_tag_version_and_changelog_must_agree(self):
        for tag, version, changelog in [('v0.2.0', '0.3.0', '## 0.3.0'),
                                         ('v0.2.0', '0.2.0', '## 0.1.0'),
                                         ('main', '0.2.0', '## 0.2.0')]:
            with self.assertRaises(ValueError):
                release.check_version(tag, version, changelog)
        release.check_version('v0.2.0', '0.2.0', '## 0.2.0 — date\n')

    def test_workflow_has_manual_and_repository_boundaries(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/release.yml').read_text())
        self.assertEqual(set(workflow.get('on', workflow.get(True))), {'workflow_dispatch'})
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        for name in ('testpypi', 'pypi'):
            job = workflow['jobs'][name]
            self.assertEqual(job['environment'], name)
            self.assertEqual(job['permissions'], {'id-token': 'write', 'contents': 'read'})
            self.assertIn('inputs.upload', job['if'])
            self.assertFalse(any('run' in step for step in job['steps']))
