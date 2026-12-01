"""Only public Store methods; no SQL and no schema migration."""
from datetime import datetime, timezone
import json

def jobs_by_id(store):
    return {j['id']: j for j in store.list_jobs(include_deleted=True)}

def monitor_jobs(store):
    """Known sends and unresolved possible sends, from append-only audit evidence.

    receipt_unknown also occurs before the effect boundary. Only the engine's
    interrupted marker or a positive application receipt establishes a possible
    send. A proven no-effect outcome clears that attempt, never an earlier send.
    This read-only eligibility does not change delivery/retry authorization.
    """
    confirmed, attempts, active, evidence = set(), {}, {}, {}
    for delivery in store.list_deliveries():
        job_id = delivery['job_id']
        status, reason, kind = delivery['status'], delivery['reason_code'], delivery['kind']
        positive = kind == 'attempt' and status == 'unverified' and reason in {
            'application_confirmed_greeting_unknown', 'application_confirmed_attachment_unknown'}
        if status == 'sent' or positive:
            confirmed.add(job_id)
        if kind == 'attempt' and status == 'unverified' and reason == 'interrupted':
            key = delivery['id']
            attempts[key] = dict(job_id=job_id, batch_id=delivery['batch_id'], terminal=False)
            active[job_id] = key
            evidence[key] = key
        elif kind == 'attempt':
            key = active.get(job_id)
            attempt = attempts.get(key)
            if attempt and attempt['batch_id'] == delivery['batch_id']:
                evidence[delivery['id']] = key
                if status == 'unverified':
                    # A real uncertain outcome cannot be erased by a later
                    # no-click marker, even if historical rows reuse a batch.
                    attempt['terminal'] = True
                elif (status == 'skipped' and reason == 'not_started'
                        and delivery['batch_id'] is not None and not attempt['terminal']):
                    del attempts[key]
        elif kind in {'readonly_retry', 'reconcile'}:
            try:
                detail = json.loads(delivery['error_detail'])
                resolution = detail if kind == 'readonly_retry' else detail.get('reconciliation')
                if not isinstance(resolution, dict) or resolution.get('job_id') != job_id:
                    continue
                target = resolution.get('latest_delivery_id')
                key = evidence.get(target)
                attempt = attempts.get(key)
                if attempt and attempt['job_id'] == job_id:
                    evidence[delivery['id']] = key
                    not_applied = (kind == 'readonly_retry' and status == 'pending'
                        and reason == 'readonly_not_applied' and resolution.get('status') == 'not_applied')
                    not_sent = (kind == 'reconcile' and status == 'failed'
                        and reason == 'not_sent' and resolution.get('status') == 'not_sent')
                    if not_applied or not_sent:
                        del attempts[key]
            except (ValueError, TypeError, AttributeError):
                # Missing or ambiguous historical linkage cannot revoke eligibility.
                continue
    eligible = confirmed | {attempt['job_id'] for attempt in attempts.values()}
    return {i: j for i, j in jobs_by_id(store).items() if i in eligible}


# Compatibility for existing monitor/watch callers; both use the same policy.
sent_jobs = monitor_jobs

def ingest(store, platform, events, *, cursor=None):
    with store.transaction():
        all_jobs = jobs_by_id(store)
        eligible = {(j['platform'], str(j['platform_job_id'])): j for j in monitor_jobs(store).values()}
        seen = {(all_jobs[r['job_id']]['platform'], r['message_id'], r['direction']) for r in store.list_replies()}
        added = 0
        for event in events:
            direction = {'incoming':'inbound','outgoing':'outbound'}.get(event.direction)
            key = (event.platform, event.message_id, direction)
            job = eligible.get((event.platform, event.platform_job_id))
            if (event.platform != platform or direction is None or not event.message_id
                    or not job or key in seen):
                continue
            store.add_reply(job['id'], message_id=event.message_id, direction=direction, body=event.body,
                            occurred_at=datetime.fromtimestamp(event.occurred_at, timezone.utc).isoformat(), chat_url=event.chat_url,
                            id_origin='application_status' if event.platform == '51job' and event.extra.get('id_origin') == 'application_status' else 'platform')
            seen.add(key)
            added += 1
        if cursor is not None:
            cursor.commit(store)
        return added
