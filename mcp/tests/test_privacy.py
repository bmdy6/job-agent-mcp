"""Synthetic privacy boundaries and three-ledger recovery; no external providers."""
from contextlib import redirect_stdout
import io
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from job_agent import privacy
from job_agent.cli import main
from job_agent.engine.models import Job, Status, Reason
from job_agent.store import SQLiteDeliveryStore
from job_agent.service.greeting_cache import GreetingCache
from job_agent.store.connections import usage_ledger


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.env = patch.dict(os.environ, JOB_AGENT_HOME=str(self.home), JOB_AGENT_TESTING='1')
        self.env.start()
        self.addCleanup(self.env.stop)
        self.markers = ['PRIVATE_RESUME', 'PRIVATE_JD', 'PRIVATE_HR', 'PRIVATE_TOKEN',
                        'PRIVATE_CHAT_ID', '/private/synthetic/PRIVATE_PATH', 'https://example.org/?secret=PRIVATE_QUERY']
        self.secret = '\n'.join(self.markers)
        self.store = SQLiteDeliveryStore(self.home / 'jobs.sqlite3')
        self.addCleanup(self.store.close)
        self.job = Job('boss', 'synthetic-job', 'https://example.org/synthetic')
        self.store.add(self.job)
        self.store.update(self.job, Status.UNVERIFIED, Reason.RECEIPT_UNKNOWN, attempted_at=100)
        self.store.pause_platform('boss')
        self.store.connection.execute('UPDATE jobs SET jd=?', (self.secret,))
        self.store.connection.execute("INSERT INTO notifications(kind,dedupe_key,channel,title,body,created_at,receipt) VALUES('reply','synthetic','telegram','title',?,'now',?)",
                                      (self.secret, json.dumps({'target': self.secret})))
        self.store.record_delivery(1, status='failed', reason_code=self.secret)
        self.store.connection.commit()
        with GreetingCache() as cache:
            cache.claim('synthetic-claim')
        with usage_ledger() as db:
            db.execute("INSERT INTO calls VALUES('synthetic','run','scoring','today','fake','reserved','{}',NULL,NULL)")
        (self.home / 'config.yaml').write_text(self.secret)
        folder = self.home / 'nested' / 'private'
        folder.mkdir(parents=True)
        (folder / 'dashboard.html').write_text(self.secret)

    def test_diagnostics_cli_preview_export_no_sensitive_content_or_home_writes(self):
        before = sorted(str(p) for p in self.home.rglob('*'))
        output = self.root / 'support.json'
        for args in (['privacy', 'diagnostics'], ['privacy', 'diagnostics', '--output', str(output), '--confirm']):
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(args), 0)
            for marker in self.markers:
                self.assertNotIn(marker, stdout.getvalue())
        report = json.loads(output.read_text())
        self.assertEqual(report['databases']['jobs.sqlite3']['counts']['notifications'], 1)
        for marker in self.markers:
            self.assertNotIn(marker, output.read_text())
        self.assertEqual(before, sorted(str(p) for p in self.home.rglob('*')))
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(main_silent(['privacy', 'diagnostics', '--output', str(output), '--confirm']), 1)

    def test_wal_backup_restore_preserves_actual_guards_budget_claim_and_outbox(self):
        self.store.connection.execute('PRAGMA journal_mode=WAL')
        self.store.connection.execute('UPDATE jobs SET title=?', ('WAL_COMMITTED',))
        self.store.connection.commit()
        self.assertTrue((self.home / 'jobs.sqlite3-wal').exists())
        saved, restored = self.root / 'backup', self.root / 'restored'
        with self.assertRaises(ValueError):
            privacy.backup(self.home, saved)
        privacy.backup(self.home, saved, writers_stopped=True)
        self.assertTrue(privacy.restore(saved, restored)['preview'])
        self.assertFalse(restored.exists())
        privacy.restore(saved, restored, confirm=True, writers_stopped=True)
        with SQLiteDeliveryStore(restored / 'jobs.sqlite3') as store:
            self.assertIn('boss', store.paused_platforms())
            record = store.records()[0]
            self.assertEqual(record.status, Status.UNVERIFIED)
            self.assertEqual(record.attempted_at, 100)
            from job_agent.engine.queue import DeliveryEngine
            from job_agent.engine.adapters import FakeAdapter
            from job_agent.engine.preflight import FakePreflight
            from job_agent.engine.spaces import FakeTaskSpaces
            from job_agent.config.engine import EngineSettings
            cfg = EngineSettings(platforms={'boss': {'enabled': True, 'greeting': 'synthetic', 'greeting_max_length': 20,
                                 'attachment_name': 'synthetic', 'interval_seconds': 0}})
            adapter = FakeAdapter()
            engine = DeliveryEngine(store, cfg, {'boss': adapter}, FakePreflight(), FakeTaskSpaces(),
                                    clock=lambda: 1800000000, sleep=lambda _: None)
            engine.run()
            self.assertNotIn('send_greeting', adapter.calls)
            store.resume_platform('boss')
            cfg.stop_on_unverified = False
            engine.run()
            self.assertNotIn('send_greeting', adapter.calls)
            store.pause_platform('boss')
            store.add(Job('boss', 'pending', 'https://example.org/pending'))
            engine.run()
            self.assertNotIn('send_greeting', adapter.calls)
            self.assertEqual(store.records()[0].status, Status.UNVERIFIED)
            self.assertEqual(store.connection.execute('SELECT title FROM jobs').fetchone()[0], 'WAL_COMMITTED')
            self.assertEqual(tuple(store.connection.execute('SELECT body,receipt FROM notifications').fetchone()),
                             (self.secret, json.dumps({'target': self.secret})))
        with patch.dict(os.environ, JOB_AGENT_HOME=str(restored)):
            with GreetingCache() as cache:
                self.assertEqual(cache.claim('synthetic-claim')[1]['reason'], 'generation_in_progress_or_interrupted')
            with usage_ledger() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM calls').fetchone()[0], 1)
                from job_agent.config import Settings
                from job_agent.service.llm_usage import day_for, reserve
                config = Settings()
                config.llm.budget.daily_calls = 1
                db.execute('UPDATE calls SET day=?', (day_for(config).isoformat(),))
            self.assertEqual(reserve(config, 'scoring', 'after-restore'), (None, 'daily_budget_exhausted'))
        self.assertEqual((restored / 'nested/private/dashboard.html').read_text(), self.secret)
        for p in saved.rglob('*'):
            self.assertEqual(p.stat().st_mode & 0o777, 0o700 if p.is_dir() else 0o600)

    def test_restore_refuses_corruption_traversal_existing_home_and_symlinks(self):
        saved, dest = self.root / 'backup', self.root / 'new'
        privacy.backup(self.home, saved, writers_stopped=True)
        with self.assertRaises(ValueError):
            privacy.restore(saved, self.home, confirm=True, writers_stopped=True)
        with self.assertRaises(ValueError):
            privacy.restore(saved, dest, confirm=True)
        manifest = saved / 'manifest.json'
        original = manifest.read_text()
        value = json.loads(original)
        value['files']['../escape'] = 'fake'
        manifest.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            privacy.restore(saved, dest)
        manifest.write_text(original)
        (saved / 'data/config.yaml').write_text('corrupt')
        with self.assertRaises(ValueError):
            privacy.restore(saved, dest, confirm=True, writers_stopped=True)
        self.assertFalse(dest.exists())
        (self.home / 'link').symlink_to(self.root / 'external')
        with self.assertRaises(ValueError):
            privacy.backup(self.home, self.root / 'other', writers_stopped=True)

    def test_permissions_fail_closed_preview_never_creates_and_no_raw_errors(self):
        output = self.root / 'backup'
        self.assertEqual(main_silent(['privacy', 'backup', '--output', str(output)]), 0)
        self.assertFalse(output.exists())
        link = self.root / 'home-link'
        link.symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            privacy.backup(self.home, link / 'recursive-backup', writers_stopped=True)
        with patch('job_agent.privacy._write', side_effect=PermissionError(self.secret)):
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(['privacy', 'backup', '--output', str(output), '--confirm', '--writers-stopped']), 1)
            for marker in self.markers:
                self.assertNotIn(marker, stdout.getvalue())
        self.assertFalse(output.exists())
        self.assertFalse(list(self.root.glob('.private-backup-*')))

    def test_malformed_restore_preview_never_reaches_notification_observer(self):
        saved = self.root / 'malformed'
        saved.mkdir()
        for value in ([], None, {'format': 1, 'writers_stopped': True, 'files': []}):
            (saved / 'manifest.json').write_text(json.dumps(value))
            with patch('job_agent.observability._alert') as alert:
                self.assertEqual(main_silent(['privacy', 'restore', '--source', str(saved),
                                              '--output', str(self.root / 'new')]), 1)
                alert.assert_not_called()
            self.assertFalse((self.root / 'new').exists())
        with patch('job_agent.privacy.diagnostics', side_effect=RuntimeError(self.secret)), patch('job_agent.observability._alert') as alert:
            self.assertEqual(main_silent(['privacy', 'diagnostics']), 1)
            alert.assert_not_called()

    def test_private_log_rotation_and_symlink_rejection_under_permissive_umask(self):
        from job_agent.logsetup import setup_logging
        previous = os.umask(0)
        root = logging.getLogger()
        old_handlers = list(root.handlers)
        root.handlers = []
        try:
            path = setup_logging('synthetic', home=self.home, max_bytes=100, backups=2, stderr_enabled=False)
            for _ in range(8):
                root.warning('synthetic rotation')
            for p in path.parent.iterdir():
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertTrue(path.with_suffix('.log.1').exists())
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            path.unlink()
            path.symlink_to(self.home / 'config.yaml')
            with self.assertRaises(OSError):
                setup_logging('synthetic', home=self.home)
        finally:
            for handler in root.handlers:
                handler.close()
            root.handlers = old_handlers
            os.umask(previous)


def main_silent(args):
    with redirect_stdout(io.StringIO()):
        return main(args)
