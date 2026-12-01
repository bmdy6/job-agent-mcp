"""Unknown receipts do not turn provisional monitoring into positive facts."""
from itertools import count
import unittest

from job_agent.store.monitoring import eligible_job_ids


EVENT_IDS = count(1)


def event(status, reason, *, batch='attempt', job=1):
    return dict(id=next(EVENT_IDS), job_id=job, batch_id=batch, status=status, reason_code=reason, kind='attempt')


class ProvisionalEligibilityTests(unittest.TestCase):
    def test_same_batch_no_effect_cancels_unknown_outcome(self):
        for reason in ('receipt_unknown', 'effect_error'):
            with self.subTest(reason=reason):
                history = [
                    event('unverified', 'interrupted'),
                    event('unverified', reason),
                ]
                self.assertEqual(eligible_job_ids(history), {1})
                history.append(event('skipped', 'not_started'))
                self.assertEqual(eligible_job_ids(history), set())

    def test_cancellation_preserves_actual_positive_receipts(self):
        for status, reason in (
            ('sent', ''),
            ('skipped', 'already_applied'),
            ('unverified', 'application_confirmed_greeting_unknown'),
            ('unverified', 'application_confirmed_attachment_unknown'),
        ):
            with self.subTest(status=status, reason=reason):
                history = [
                    event('unverified', 'interrupted'),
                    event('unverified', 'receipt_unknown'),
                    event(status, reason),
                    event('skipped', 'not_started'),
                ]
                self.assertEqual(eligible_job_ids(history), {1})

    def test_cancellation_does_not_erase_other_attempts(self):
        for batch in ('earlier', None):
            with self.subTest(batch=batch):
                history = [
                    event('unverified', 'interrupted', batch=batch),
                    event('unverified', 'receipt_unknown', batch=batch),
                    event('unverified', 'interrupted'),
                    event('unverified', 'receipt_unknown'),
                    event('skipped', 'not_started'),
                ]
                self.assertEqual(eligible_job_ids(history), {1})

    def test_legacy_no_effect_cannot_identify_unknown_attempt(self):
        history = [
            event('unverified', 'interrupted', batch=None),
            event('unverified', 'receipt_unknown', batch=None),
            event('skipped', 'not_started', batch=None),
        ]
        self.assertEqual(eligible_job_ids(history), {1})

    def test_cancellation_is_scoped_to_job_within_batch(self):
        history = [
            event('unverified', 'interrupted', job=1),
            event('unverified', 'receipt_unknown', job=1),
            event('unverified', 'interrupted', job=2),
            event('unverified', 'receipt_unknown', job=2),
            event('skipped', 'not_started', job=1),
        ]
        self.assertEqual(eligible_job_ids(history), {2})
