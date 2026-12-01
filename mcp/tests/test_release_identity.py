"""Release identity remains available when a source archive has no dist-info."""
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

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
