"""Override-layer writes and rollback stay in a synthetic private home."""
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from job_agent.config import load_config
from job_agent.service.settings import update_settings, rollback_settings


class OverrideTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name)
        env.start(); self.addCleanup(env.stop)
        self.main = self.home/'config.yaml'
        self.override = self.home/'config.override.yaml'
        self.main.write_text('engine:\n  monitor: {platforms: [boss]}\n')
        self.original = '# keep override\nengine:\n  monitor: {platforms: [boss, zhilian]} # keep comment\n'
        self.override.write_text(self.original)

    def test_preview_write_private_backup_and_exact_history_rollback(self):
        changes = {'engine.monitor.platforms': ['boss','maimai'], 'notify.enabled': True}
        preview = update_settings(changes)
        self.assertEqual({c['path']: c['file'] for c in preview['changes']},
                         {'engine.monitor.platforms':'config.override.yaml', 'notify.enabled':'config.yaml'})
        self.assertEqual(self.override.read_text(), self.original)
        result = update_settings(changes, confirm=True)
        self.assertEqual(load_config().engine.monitor.platforms, ['boss','maimai'])
        self.assertTrue(load_config().notify.enabled)
        self.assertIn('# keep comment', self.override.read_text())
        backup = Path(result['backups']['config.override.yaml'])
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual(backup.read_text(), self.original)
        rollback_settings(result['history_id'], confirm=True)
        self.assertEqual(self.override.read_text(), self.original)
        self.assertFalse(load_config().notify.enabled)

    def test_readback_failure_rolls_back_both_layers(self):
        before = self.main.read_bytes()
        real = load_config
        def loader():
            if 'maimai' in self.override.read_text():
                raise ValueError('PRIVATE FAILURE')
            return real()
        with patch('job_agent.service.settings.load_config', side_effect=loader):
            with self.assertRaisesRegex(ValueError, 'rolled back') as error:
                update_settings({'engine.monitor.platforms':['maimai'], 'notify.enabled':True}, confirm=True)
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(self.override.read_text(), self.original)

    def test_unrelated_override_does_not_steal_main_or_daily_ownership(self):
        self.override.write_text('notify: {enabled: false}\n')
        (self.home/'daily.yaml').write_text('daily: {enabled: false}\n')
        result = update_settings({'engine.monitor.platforms':['maimai'], 'daily.enabled':True}, confirm=True)
        self.assertEqual({r['file'] for r in result['changes']}, {'config.yaml','daily.yaml'})
        self.assertEqual(self.override.read_text(), 'notify: {enabled: false}\n')
