"""Release identity remains available when a source archive has no dist-info."""
from importlib.metadata import PackageNotFoundError
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from job_agent import __version__, runtime_identity


class ReleaseIdentityTests(unittest.TestCase):
    def test_uninstalled_source_archive_reports_unknown_provenance(self):
        with TemporaryDirectory() as tmp:
            module = Path(tmp) / 'mcp' / 'job_agent' / '__init__.py'
            with patch('job_agent.__file__', str(module)), \
                 patch('importlib.metadata.distribution', side_effect=PackageNotFoundError):
                identity = runtime_identity()
        self.assertEqual(identity['version'], __version__)
        self.assertEqual(identity['source'], 'unknown')
        self.assertEqual(identity['dirty'], 'unknown')
        self.assertEqual(identity['sdk'], 'unknown')

    def test_git_provenance_must_belong_to_the_loaded_module(self):
        with TemporaryDirectory() as tmp:
            module = Path(tmp) / 'mcp' / 'job_agent' / '__init__.py'
            other = Path(tmp) / 'other-install' / 'job_agent' / '__init__.py'
            for installed_file, expected in ((other, 'unknown'), (module, 'a' * 40)):
                with self.subTest(same_file=installed_file == module):
                    dist = Mock()
                    dist.locate_file.return_value = installed_file
                    dist.read_text.return_value = json.dumps({
                        'vcs_info': {'vcs': 'git', 'commit_id': 'a' * 40},
                    })
                    with patch('job_agent.__file__', str(module)), \
                         patch('importlib.metadata.distribution', return_value=dist), \
                         patch('importlib.metadata.version', return_value='1.12.0'):
                        self.assertEqual(runtime_identity()['source'], expected)
                    if installed_file != module:
                        dist.read_text.assert_not_called()
