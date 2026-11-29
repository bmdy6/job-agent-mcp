"""Monitor real attempted-but-uncertain deliveries without enabling another send."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from job_agent.engine.models import Job
from job_agent.monitor.repository import ingest, sent_jobs
from job_agent.platforms.base import ReplyEvent
from job_agent.store import Store
import test_engine
import test_monitor_delta


class EligibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'jobs.sqlite3')
        self.addCleanup(self.store.close)
        self.store.connection.executemany("INSERT INTO batches(token,jobs_json,greetings_json,attachment_name,config_hash,created_at) VALUES(?,'[]','{}','','','test')", [('old',), ('new',), ('one',)])

    def job(self, *rows):
        jid = self.store.upsert_job(platform='boss', platform_job_id=str(len(self.store.list_jobs())))
        for status, reason, kind in rows:
            self.store.record_delivery(jid, status=status, reason_code=reason, kind=kind)
        return jid

    def test_append_only_evidence_truth_table(self):
        marker = ('unverified', 'interrupted', 'attempt')
        cases = [
            ('no delivery', [], False),
            ('bare unknown', [('unverified', '', 'attempt')], False),
            ('pre-effect unknown', [('unverified', 'receipt_unknown', 'attempt')], False),
            ('legacy unknown', [('unverified', 'legacy_error', 'legacy_snapshot')], False),
            ('pending', [('pending', '', 'attempt')], False),
            ('arbitrary effect error', [('unverified', 'effect_error', 'attempt')], False),
            ('legacy interrupted', [('unverified', 'interrupted', 'legacy_event')], False),
            ('bare attachment', [('unverified', 'attachment', 'attempt')], False),
            ('legacy sent', [('sent', '', 'legacy_snapshot')], True),
            ('failed precheck', [('failed', 'precheck_error', 'attempt')], False),
            ('effect interrupted', [marker], True),
            ('effect unknown', [marker, ('unverified', 'receipt_unknown', 'attempt')], True),
            ('effect error', [marker, ('unverified', 'effect_error', 'attempt')], True),
            ('effect attachment', [marker, ('unverified', 'attachment', 'attempt')], True),
            ('effect risk', [marker, ('unverified', 'risk_control', 'attempt')], True),
            ('unlinked not started', [marker, ('skipped', 'not_started', 'attempt')], True),
            ('unlinked readonly retry', [marker, ('pending', 'readonly_not_applied', 'readonly_retry')], True),
            ('unlinked reconciled absent', [marker, ('failed', 'not_sent', 'reconcile')], True),
            ('reconciled unknown', [marker, ('unverified', 'still_unknown', 'reconcile')], True),
            ('unrelated reconcile unknown', [('unverified', 'still_unknown', 'reconcile')], False),
            ('application confirmed', [('unverified', 'application_confirmed_greeting_unknown', 'attempt')], True),
            ('application attachment unknown', [('unverified', 'application_confirmed_attachment_unknown', 'attempt')], True),
            ('sent preserved', [('sent', '', 'attempt'), marker, ('skipped', 'not_started', 'attempt')], True),
            ('new attempt after reset', [marker, ('pending', 'readonly_not_applied', 'readonly_retry'), marker], True),
        ]
        for label, rows, expected in cases:
            with self.subTest(label=label):
                jid = self.job(*rows)
                before = self.store.list_deliveries()
                self.assertEqual(jid in sent_jobs(self.store), expected)
                self.assertEqual(self.store.list_deliveries(), before)

    def test_later_not_started_preserves_earlier_attempts_and_positive_facts(self):
        for reason in ('receipt_unknown', 'application_confirmed_greeting_unknown',
                       'application_confirmed_attachment_unknown'):
            for linked in (True, False):
                with self.subTest(reason=reason, linked=linked):
                    jid = self.job()
                    self.store.record_delivery(jid, status='unverified', reason_code='interrupted', kind='attempt', batch_id='old')
                    self.store.record_delivery(jid, status='unverified', reason_code=reason, kind='attempt', batch_id='old')
                    self.assertIn(jid, sent_jobs(self.store))
                    batch = 'new' if linked else None
                    self.store.record_delivery(jid, status='unverified', reason_code='interrupted', kind='attempt', batch_id=batch)
                    self.store.record_delivery(jid, status='skipped', reason_code='not_started', kind='attempt', batch_id=batch)
                    self.assertIn(jid, sent_jobs(self.store))

    def test_linked_no_effect_clears_only_its_own_attempt(self):
        jid = self.job()
        self.store.record_delivery(jid, status='unverified', reason_code='interrupted', kind='attempt', batch_id='one')
        self.store.record_delivery(jid, status='skipped', reason_code='not_started', kind='attempt', batch_id='one')
        self.assertNotIn(jid, sent_jobs(self.store))

    def test_audit_resolution_targets_exact_attempt_and_preserves_positive_facts(self):
        for kind in ('readonly_retry', 'reconcile'):
            for earlier in (None, 'receipt_unknown', 'application_confirmed_greeting_unknown', 'application_confirmed_attachment_unknown'):
                with self.subTest(kind=kind, earlier=earlier):
                    jid = self.job()
                    if earlier:
                        self.store.record_delivery(jid, status='unverified', reason_code='interrupted', kind='attempt', batch_id='old')
                        self.store.record_delivery(jid, status='unverified', reason_code=earlier, kind='attempt', batch_id='old')
                    self.store.record_delivery(jid, status='unverified', reason_code='interrupted', kind='attempt', batch_id='new')
                    target = self.store.record_delivery(jid, status='unverified', reason_code='receipt_unknown', kind='attempt', batch_id='new')
                    evidence = {'job_id': jid, 'latest_delivery_id': target, 'status': 'not_applied' if kind == 'readonly_retry' else 'not_sent'}
                    detail = evidence if kind == 'readonly_retry' else {'reconciliation': evidence}
                    self.store.record_delivery(jid, status='pending' if kind == 'readonly_retry' else 'failed',
                        reason_code='readonly_not_applied' if kind == 'readonly_retry' else 'not_sent',
                        kind=kind, error_detail=json.dumps(detail))
                    self.assertEqual(jid in sent_jobs(self.store), earlier is not None)

    def test_unknown_and_unrelated_jobs_never_receive_replies(self):
        for rows in ([], [('unverified', 'receipt_unknown', 'attempt')]):
            jid = self.job(*rows)
            event = ReplyEvent('boss', str(jid), self.store.get_job(jid)['platform_job_id'], '', '',
                               'incoming', 'reply', time.time(), '')
            self.assertEqual(ingest(self.store, 'boss', [event]), 0)
        self.assertEqual(self.store.list_replies(), [])


class EngineEvidenceTests(unittest.TestCase):
    setUp = test_engine.EngineTest.setUp
    make_engine = test_engine.EngineTest.make_engine
    jobs = test_engine.EngineTest.jobs

    def test_real_engine_not_started_does_not_erase_older_receipt(self):
        job = self.jobs(1)[0]
        self.engine.enqueue([job])
        jid = self.store.list_jobs()[0]['id']
        self.store.connection.execute("INSERT INTO batches(token,jobs_json,greetings_json,attachment_name,config_hash,created_at) VALUES('old','[]','{}','','','test')")
        self.store.record_delivery(jid, status='unverified', reason_code='interrupted', kind='attempt', batch_id='old')
        self.store.record_delivery(jid, status='unverified', reason_code='receipt_unknown', kind='attempt', batch_id='old')
        error = RuntimeError('proved no click in this attempt')
        error.code = 'not_started'
        # Simulate an already queued historical attempt; production's duplicate
        # guard normally prevents this sequence, and remains unchanged.
        with patch.object(self.store, 'duplicate_for', return_value=False), patch.object(self.adapter, 'send_greeting', side_effect=error):
            self.engine.run()
        self.assertEqual(self.store.list_deliveries()[-1]['reason_code'], 'not_started')
        self.assertIn(jid, sent_jobs(self.store))
        self.assertTrue(self.store.history_blocked(jid))

    def test_same_unknown_reason_has_different_eligibility_at_effect_boundary(self):
        self.cfg.stop_on_unverified = False
        self.engine = self.make_engine()
        job = self.jobs(1)[0]
        self.engine.enqueue([job])
        self.adapter.applied = None
        self.engine.run()
        self.assertEqual(self.store.list_deliveries()[-1]['reason_code'], 'receipt_unknown')
        self.assertEqual(sent_jobs(self.store), {})

        other = Job('boss', 'effect', 'https://example.invalid/effect')
        self.engine.enqueue([other])
        self.adapter.applied = False
        self.adapter.receipt = False
        self.engine.run()
        self.assertEqual(self.store.list_deliveries()[-1]['reason_code'], 'receipt_unknown')
        ids = sent_jobs(self.store)
        self.assertEqual([j['platform_job_id'] for j in ids.values()], ['effect'])
        calls = self.adapter.calls.count('send_greeting')
        self.make_engine().run()
        self.assertEqual(self.adapter.calls.count('send_greeting'), calls)
        self.assertTrue(self.store.history_blocked(next(iter(ids))))


class UncertainDeltaTests(test_monitor_delta.DeltaTests):
    def setUp(self):
        super().setUp()
        # Use a real engine-produced uncertain attempt rather than a bare status.
        fixture = test_engine.EngineTest()
        fixture.setUp()
        try:
            fixture.engine.enqueue([Job('boss', 'job', 'https://example.invalid/job')])
            fixture.adapter.receipt = False
            fixture.engine.run()
            deliveries = fixture.store.list_deliveries()
        finally:
            fixture.doCleanups()
        # The parent fixture has a sent job; use another database with identical identity.
        self.store.close()
        self.store = Store(Path(self.temp.name) / 'uncertain.sqlite3')
        self.job = self.store.upsert_job(platform='boss', platform_job_id='job')
        for row in deliveries:
            self.store.record_delivery(self.job, status=row['status'], reason_code=row['reason_code'], kind=row['kind'])

    def test_uncertain_reply_persists_with_cursor_and_dedup_after_reopen(self):
        result, clicks = self.poll([self.row(unread=1)])
        self.assertEqual(result['added'], 1)
        self.assertEqual(len(clicks), 1)
        self.assertEqual(self.store.monitor_conversations('boss')['session']['last_message_id'], '123')
        self.store.close()
        self.store = Store(Path(self.temp.name) / 'uncertain.sqlite3')
        self.assertEqual(self.poll([self.row(unread=1)])[0]['added'], 0)
        self.assertEqual(len(self.store.list_replies()), 1)
