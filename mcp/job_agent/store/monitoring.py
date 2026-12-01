"""Read-only reply eligibility; deliberately separate from delivery success/retry."""
import json


NEGATIVE_AUDITS = {
    ('readonly_retry', 'pending', 'readonly_not_applied'): 'not_applied',
    ('reconcile', 'failed', 'not_sent'): 'not_sent',
}


def _audit_target(row, expected):
    try:
        evidence = json.loads(row['error_detail'])
    except (TypeError, ValueError):
        return None
    if row['kind'] == 'reconcile' and isinstance(evidence, dict):
        evidence = evidence.get('reconciliation')
    if not isinstance(evidence, dict) or evidence.get('status') != expected:
        return None
    job, target = evidence.get('job_id'), evidence.get('latest_delivery_id')
    if type(job) is int and job == row['job_id'] and type(target) is int:
        return target
    return None


def eligible_job_ids(deliveries):
    confirmed, boundaries, attempt_rows = set(), set(), {}
    for row in deliveries:  # Store supplies immutable events in insertion order.
        job, batch = row['job_id'], row['batch_id']
        kind, status, reason = row['kind'], row['status'], row['reason_code']
        attempt = (job, batch)
        if status == 'sent' or (status == 'skipped' and reason == 'already_applied') or (
                status == 'unverified' and reason in {
                    'application_confirmed_greeting_unknown',
                    'application_confirmed_attachment_unknown'}):
            confirmed.add(job)
        if kind == 'attempt' and status == 'unverified':
            if reason == 'interrupted':
                boundaries.add(attempt)
            if batch is not None and attempt in boundaries:
                attempt_rows[row['id']] = attempt
        elif kind == 'attempt' and status == 'skipped' and reason == 'not_started' and batch is not None:
            boundaries.discard(attempt)
        elif expected := NEGATIVE_AUDITS.get((kind, status, reason)):
            # Only a verified result linked to a previous row of this job can
            # cancel that batch's possible effect. Positive history is separate.
            target = attempt_rows.get(_audit_target(row, expected))
            if target and target[0] == job:
                boundaries.discard(target)
    return confirmed | {job for job, _ in boundaries}
