"""Recovery must not consume SQLite state outside the verified snapshot."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from job_agent import privacy


class PrivacyRestoreRegressionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        environment = patch.dict(os.environ, JOB_AGENT_HOME=str(self.home), JOB_AGENT_TESTING='1')
        environment.start()
        self.addCleanup(environment.stop)
        with closing(sqlite3.connect(self.home / 'jobs.sqlite3')) as db:
            db.execute('CREATE TABLE platform_pauses (platform TEXT PRIMARY KEY)')
            db.execute("INSERT INTO platform_pauses VALUES ('boss')")
            db.commit()
        self.saved = self.root / 'backup'
        privacy.backup(self.home, self.saved, writers_stopped=True)
        self.snapshot = self.saved / 'data' / 'jobs.sqlite3'
        self.destination = self.root / 'restored'

    def test_unhashed_committed_wal_is_rejected_in_preview_and_restore(self):
        # Establish WAL mode before hashing so the subsequent commit changes only
        # the WAL, not the manifest-covered main database.
        with closing(sqlite3.connect(self.snapshot)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            manifest_path = self.saved / 'manifest.json'
            manifest = json.loads(manifest_path.read_text())
            manifest['files']['jobs.sqlite3'] = privacy._digest(self.snapshot)
            manifest_path.write_text(json.dumps(manifest))
            db.execute('DELETE FROM platform_pauses')
            db.commit()
            self.assertTrue(self.snapshot.with_name('jobs.sqlite3-wal').exists())
            self.assertEqual(privacy._digest(self.snapshot), manifest['files']['jobs.sqlite3'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM platform_pauses').fetchone()[0], 0)
            for confirm in (False, True):
                with self.subTest(confirm=confirm):
                    with self.assertRaises(ValueError):
                        privacy.restore(self.saved, self.destination, confirm=confirm, writers_stopped=True)
                    self.assertFalse(self.destination.exists())

    def test_restore_copies_verified_database_without_reopening_sqlite(self):
        expected = self.snapshot.read_bytes()
        with patch('job_agent.privacy.read_connection', side_effect=AssertionError('SQLite reopen')), \
                patch('job_agent.privacy.sqlite3.connect', side_effect=AssertionError('SQLite reopen')):
            result = privacy.restore(self.saved, self.destination, confirm=True, writers_stopped=True)
        self.assertTrue(result['restored'])
        restored = self.destination / 'jobs.sqlite3'
        self.assertEqual(restored.read_bytes(), expected)
        self.assertEqual(restored.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute('SELECT platform FROM platform_pauses').fetchall(), [('boss',)])

    def test_other_sqlite_sidecars_including_dangling_links_are_rejected(self):
        for suffix in ('-shm', '-journal', '-wal'):
            with self.subTest(suffix=suffix):
                sidecar = self.snapshot.with_name(self.snapshot.name + suffix)
                sidecar.symlink_to(self.root / 'missing')
                try:
                    with self.assertRaises(ValueError):
                        privacy.restore(self.saved, self.destination, confirm=True, writers_stopped=True)
                    self.assertFalse(self.destination.exists())
                finally:
                    sidecar.unlink()
