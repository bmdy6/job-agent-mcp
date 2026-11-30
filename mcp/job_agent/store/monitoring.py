"""Read-only reply eligibility; deliberately separate from delivery success/retry."""


def eligible_job_ids(deliveries):
    confirmed, boundaries = set(), {}
    for row in deliveries:  # Store supplies immutable events in insertion order.
        job = row['job_id']
        attempt = (job, row['batch_id'])
        status, reason = row['status'], row['reason_code']
        if status == 'sent' or (status == 'skipped' and reason == 'already_applied') or (
                status == 'unverified' and reason in {
                    'application_confirmed_greeting_unknown',
                    'application_confirmed_attachment_unknown'}):
            confirmed.add(job)
        if status == 'unverified' and reason == 'interrupted':
            boundaries[attempt] = True
        elif status == 'skipped' and reason == 'not_started' and row['batch_id'] is not None:
            # The adapter proved no effect. Cancel only this attempt's provisional
            # write-before-effect marker, never an earlier positive application.
            # NULL legacy batch IDs cannot prove two rows belong to one attempt.
            boundaries.pop(attempt, None)
        elif status == 'unverified' and boundaries.get(attempt):
            confirmed.add(job)
    return confirmed | {job for job, batch in boundaries}
