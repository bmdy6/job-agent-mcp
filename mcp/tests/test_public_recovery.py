"""Public synthetic upgrade/rollback contracts; never require Git history."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from job_agent.config import load_config
from job_agent.store import Store, SCHEMA_VERSION
from job_agent.store import SQLiteDeliveryStore
import test_deploy as harness

deploy = harness.deploy

FIXTURES = Path(__file__).with_name('fixtures')
# Frozen synthetic old config; explicit values must survive upgrade and rollback.
OLD_CONFIG = b'engine: {backend: own, platforms: {boss: {enabled: false, daily_limit: 2}}}\nnotify: {enabled: false}\ndaily: {enabled: false}\n'


class PublicRecoveryTests(unittest.TestCase):
    build = harness.DeployTests.build
    perform = harness.DeployTests.perform
    # Reuse the isolated transaction harness, not its toy migration assertions.
    def setUp(self):
        harness.DeployTests.setUp(self)
        (self.home/'jobs.sqlite3').unlink()
        with closing(sqlite3.connect(self.home/'jobs.sqlite3')) as db:
            db.executescript((FIXTURES/'public-v6.sql').read_text())
        self.config = OLD_CONFIG
        (self.home/'config.yaml').write_bytes(self.config)
        (self.home/'monitor-state.json').write_text(json.dumps({
            'boss': {'count': 0, 'reason_code': 'ok', 'last_success_at': 1767225600}}))
        self.schema = SCHEMA_VERSION

    def migrate(self, runtime):
        with Store(self.home/'jobs.sqlite3', migrate=True) as store:
            self.assertEqual(store.schema_version, SCHEMA_VERSION)
            self.assertEqual(store.connection.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def assert_old(self):
        self.assertEqual(deploy.schema_version(self.home/'jobs.sqlite3'), 6)
        with closing(sqlite3.connect(self.home/'jobs.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT status,reason_code FROM deliveries').fetchall(),
                             [('unverified', 'interrupted')])
        self.assertEqual((self.home/'config.yaml').read_bytes(), self.config)

    def test_public_upgrade_and_guarded_rollback(self):
        with self.assertRaisesRegex(ValueError, 'explicit'):
            Store(self.home/'jobs.sqlite3')
        self.assert_old()
        with patch.dict('os.environ', JOB_AGENT_HOME=str(self.home)):
            before = load_config().model_dump(mode='json')
        self.perform()
        with Store(self.home/'jobs.sqlite3') as store:
            self.assertEqual(store.schema_version, SCHEMA_VERSION)
            self.assertEqual(store.monitor_state()['boss']['last_success_at'], 1767225600)
        queue = SQLiteDeliveryStore(self.home/'jobs.sqlite3', dry_run=False)
        try:
            self.assertTrue(queue.history_blocked(1))
            self.assertEqual(queue.records()[0].status.value, 'unverified')
        finally:
            queue.close()
        events = list(self.launchd.events)
        with self.assertRaisesRegex(ValueError, 'restore-database'):
            self.app.rollback()
        self.assertEqual(self.launchd.events, events)
        with Store(self.home/'jobs.sqlite3') as store:
            store.upsert_job(platform='boss', platform_job_id='post-upgrade', title='Synthetic new job')
        receipt = self.app.rollback(restore_database=True)
        self.assert_old()
        with closing(sqlite3.connect(Path(receipt['safety_backup'])/'jobs.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 2)
        with patch.dict('os.environ', JOB_AGENT_HOME=str(self.home)):
            self.assertEqual(load_config().model_dump(mode='json'), before)

    def test_public_failed_health_restores_old_database_and_config(self):
        with patch.object(self.launchd, 'healthy', side_effect=RuntimeError('synthetic health failure')):
            with self.assertRaisesRegex(RuntimeError, 'health failure'):
                self.perform()
        self.assert_old()
        self.assertFalse((self.home/'runtime/current').exists())

    def test_public_future_schema_rejected_without_downgrade(self):
        with closing(sqlite3.connect(self.home/'jobs.sqlite3')) as db:
            db.execute(f'PRAGMA user_version={SCHEMA_VERSION+1}')
        before = (self.home/'jobs.sqlite3').read_bytes()
        with self.assertRaises(ValueError):
            Store(self.home/'jobs.sqlite3', migrate=True)
        self.assertEqual((self.home/'jobs.sqlite3').read_bytes(), before)
