"""Lifecycle and historical queue regressions; all state is isolated."""
import json
import itertools
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.base import FakeBrowser
from job_agent.monitor.runtime import run
from job_agent.monitor.poller import Monitor
from job_agent.store import Store
import test_monitor_notification_groups as groups


class MonitorHygieneTests(unittest.TestCase):
    def test_daemon_ticks_share_one_run_and_restart_gets_new_identity(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            with Store() as store:
                # A prior lifecycle must not donate its identity to the next one.
                store.save_run('monitor', {'run_id': 'old', 'state': 'stopped', 'started_at': 1})
            ticks = []
            clock = itertools.count(0, 61)
            original_poll = Monitor.poll_once
            def poll(monitor, **kwargs):
                result = original_poll(monitor, **kwargs)
                ticks.append(result['run_id'])
                self.assertEqual(monitor.store.connection.execute(
                    "SELECT count(*) FROM runs WHERE kind='monitor' AND status='running'"
                ).fetchone()[0], 1)
                return result
            with patch('job_agent.monitor.runtime.create_browser', return_value=FakeBrowser()), \
                 patch('job_agent.monitor.runtime.create_sources', return_value=[]), \
                 patch('job_agent.monitor.runtime.Monitor.poll_once', autospec=True, side_effect=poll), \
                 patch('job_agent.monitor.runtime.time.monotonic', side_effect=lambda: next(clock)), \
                 patch('job_agent.monitor.runtime.time.sleep'):
                self.assertEqual(run(should_stop=lambda: len(ticks) >= 4), 0)
            with Store() as store:
                rows = store.connection.execute("SELECT * FROM runs WHERE kind='monitor'").fetchall()
                self.assertEqual(len(rows), 2)
                row = next(row for row in rows if row['run_id'] != 'old')
                self.assertEqual(row['status'], 'stopped')
                self.assertTrue(row['finished_at'])
                summary = json.loads(row['summary'])
                self.assertEqual(len(set(ticks)), 4)
                self.assertEqual(summary['result']['run_id'], ticks[-1])
                self.assertEqual(summary['run_id'], row['run_id'])

    def test_cleanup_dry_run_apply_and_repeat(self):
        script = Path(__file__).resolve().parents[2] / 'scripts/cleanup-runtime-hygiene.py'
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            with Store() as store:
                for index in range(3):
                    store.save_run('monitor', {'run_id': str(index), 'started_at': index + 1, 'state': 'running'})
                for index, reason in enumerate(('application_confirmed_greeting_unknown',
                        'application_confirmed_attachment_unknown', 'other')):
                    job = store.upsert_job(platform='boss', platform_job_id=str(index))
                    store.connection.execute('INSERT INTO delivery_queue(job_id,status,reason_code) VALUES(?,?,?)',
                                             (job, 'unverified', reason))
            db = Path(home) / 'jobs.sqlite3'
            before = db.read_bytes()
            def invoke(*args):
                return json.loads(subprocess.check_output([sys.executable, str(script), '--db', str(db), *args], text=True))
            dry = invoke()
            self.assertEqual(invoke('--dry-run'), dry)
            self.assertEqual(dry['before'], {'monitor_running': 3, 'monitor_superseded': 0,
                                             'delivery_reconcilable': 2, 'delivery_sent': 0})
            self.assertEqual(db.read_bytes(), before)
            self.assertEqual(dry['changes'], {'monitor_superseded': 2, 'delivery_sent': 2})
            applied = invoke('--apply')
            self.assertEqual(applied['after'], dry['after'])
            self.assertEqual(invoke('--apply')['changes'], {'monitor_superseded': 0, 'delivery_sent': 0})
            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("SELECT run_id FROM runs WHERE status='running'").fetchone()[0], '2')
                self.assertEqual(conn.execute("SELECT count(*) FROM delivery_queue WHERE status='unverified'").fetchone()[0], 1)

    def test_cleanup_rolls_back_both_actions_on_failure(self):
        script = Path(__file__).resolve().parents[2] / 'scripts/cleanup-runtime-hygiene.py'
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            with Store() as store:
                for index in range(2):
                    store.save_run('monitor', {'run_id': str(index), 'state': 'running'})
                job = store.upsert_job(platform='boss', platform_job_id='fixture')
                store.connection.execute("INSERT INTO delivery_queue(job_id,status,reason_code) VALUES(?,'unverified','application_confirmed_greeting_unknown')", (job,))
                store.connection.execute("CREATE TRIGGER reject_cleanup BEFORE UPDATE ON delivery_queue BEGIN SELECT RAISE(ABORT,'fixture'); END")
            db = Path(home) / 'jobs.sqlite3'
            result = subprocess.run([sys.executable, str(script), '--db', str(db), '--apply'], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM runs WHERE status='running'").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT status FROM delivery_queue").fetchone()[0], 'unverified')



class LegacyTerminalTests(unittest.TestCase):
    setUp = groups.ReplyGroupTests.setUp
    add_reply = groups.ReplyGroupTests.add_reply
    legacy = groups.ReplyGroupTests.legacy
    old_title = groups.ReplyGroupTests.old_title
    old_prefix = groups.ReplyGroupTests.old_prefix
    old_url = groups.ReplyGroupTests.old_url

    def test_sent_legacy_group_is_terminal_but_pending_stays_safe(self):
        from job_agent.monitor.notifications import poll_replies
        self.legacy('甲' * 1400, draft='unknown old tail', cache=False)
        before = self.store.notifications()
        with patch('job_agent.monitor.notifications.log.warning') as warning, patch('job_agent.notify.send_one') as send:
            for _ in range(3):
                self.assertEqual(poll_replies(self.store, self.config)['failed'], 0)
            warning.assert_not_called()
            send.assert_not_called()
        self.assertEqual(self.store.notifications(), before)
        self.store.connection.execute("UPDATE notifications SET status='pending'")
        with patch('job_agent.notify.send_one') as send:
            self.assertEqual(poll_replies(self.store, self.config)['failed'], 1)
            send.assert_not_called()
