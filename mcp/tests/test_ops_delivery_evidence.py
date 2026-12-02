"""Synthetic audit rows must retain their source semantics in ops intake."""
import unittest
from tests import test_auto_ops as fixtures
from job_agent.ops.check import collect

AT, stamp = fixtures.AT, fixtures.stamp


class DeliveryEvidenceTests(unittest.TestCase):
    setUp = fixtures.OpsTests.setUp
    job = fixtures.OpsTests.job

    def incidents(self):
        return collect(self.store, self.config, self.home, AT, free_mb=9999)['incidents']

    def test_reconciliation_bookkeeping_is_not_an_apply_failure(self):
        for outcome, status in (('sent_confirmed', 'sent'), ('still_unknown', 'unverified'),
                                ('not_sent', 'failed')):
            jid = self.job(key=outcome)
            self.store.record_delivery(jid, status=status, reason_code=outcome,
                                       kind='reconcile', created_at=stamp(AT-10))
        reasons = {v['reason_code'] for v in self.incidents()}
        self.assertTrue(reasons.isdisjoint({'sent_confirmed', 'still_unknown', 'not_sent'}))

    def test_pause_queue_snapshot_is_not_a_new_account_challenge(self):
        jid = self.job()
        self.store.record_delivery(jid, status='pending', reason_code='risk_control',
                                   created_at=stamp(AT-10))
        self.assertNotIn('risk_control', {v['reason_code'] for v in self.incidents()})

    def test_fresh_authoritative_pause_projections_are_not_new_incidents(self):
        for reason in ('ops_deep_suspended','platform_paused','login_paused','risk_control_paused'):
            self.store.record_delivery(self.job(key=reason),status='pending',reason_code=reason,
                                       created_at=stamp(AT-10))
        self.assertTrue({'ops_deep_suspended','platform_paused','login_paused','risk_control_paused'}
                        .isdisjoint({v['reason_code'] for v in self.incidents()}))

    def test_original_uncertainty_survives_reconciliation(self):
        jid = self.job()
        self.store.record_delivery(jid, status='unverified', reason_code='receipt_unknown',
                                   created_at=stamp(AT-20))
        self.store.record_delivery(jid, status='unverified', reason_code='still_unknown',
                                   kind='reconcile', created_at=stamp(AT-10))
        self.assertIn('receipt_unknown', {v['reason_code'] for v in self.incidents()})

    def test_real_challenges_and_unknown_reconciliation_fail_closed(self):
        for key, status, reason, kind in (
            ('risk', 'failed', 'risk_control', 'attempt'),
            ('login', 'unverified', 'login_required', 'attempt'),
            ('redirect', 'failed', 'unexpected_redirect', 'attempt'),
            ('unknown', 'unverified', 'new_reconciliation_failure', 'reconcile'),
            ('greeting', 'unverified', 'application_confirmed_greeting_unknown', 'attempt'),
            ('cooldown', 'skipped', 'cooldown', 'attempt'),
        ):
            self.store.record_delivery(self.job(key=key), status=status, reason_code=reason,
                                       kind=kind, created_at=stamp(AT-10))
        self.assertTrue({'risk_control', 'login_required', 'unexpected_redirect',
                         'new_reconciliation_failure', 'application_confirmed_greeting_unknown',
                         'cooldown'} <= {v['reason_code'] for v in self.incidents()})
