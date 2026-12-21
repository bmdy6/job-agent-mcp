"""Durable ownership, independent of queue snapshots and delivery receipts."""
import json

from job_agent.store.clock import now
from job_agent.store.daily import DailyQueue

KEY = 'manual_application:'


def owned_ids(store):
    return {row[0] for row in store.connection.execute(
        "SELECT job_id FROM source_history WHERE action='manual_application'")}


def owned(store, job_id):
    return store.connection.execute(
        'SELECT 1 FROM source_history WHERE source_key=?', (KEY + str(job_id),)).fetchone() is not None


def assign(store, jobs):
    """Freeze the routing score before any daily preview. Never release on rescore."""
    with store.transaction():
        store.connection.executemany(
            """INSERT INTO source_history(source_key,job_id,action,detail,occurred_at)
               VALUES(?,?,'manual_application',?,?) ON CONFLICT(source_key) DO NOTHING""",
            [(KEY + str(j['id']), j['id'], json.dumps({'tier_score': j['tier_score']}), now()) for j in jobs])


def mark(store, job_id, decision):
    if decision not in {'applied', 'skip'}:
        raise ValueError('Unknown manual decision')
    with store.transaction():
        if not owned(store, job_id):
            raise ValueError('Not a manual application')
        key = KEY + 'decision:' + str(job_id)
        previous = store.connection.execute('SELECT action FROM source_history WHERE source_key=?', (key,)).fetchone()
        action = 'job_agent_application_event' if decision == 'applied' else 'manual_skip'
        if previous:
            if previous[0] != action:
                raise ValueError('Manual decision already recorded')
            return
        stamp = now()
        job = store.get_job(job_id)
        detail = json.dumps(dict(job_id=str(job_id), event='manual_applied', time=stamp,
                                 platform=job['platform'], company=job['company'], title=job['title'])) if decision == 'applied' else ''
        store.connection.execute(
            'INSERT INTO source_history(source_key,job_id,action,detail,occurred_at) VALUES(?,?,?,?,?)',
            (key, job_id, action, detail, stamp))


class CooldownView(DailyQueue):
    """Use the daily checks on a plain monitor store or a read-only CLI snapshot."""

    def __init__(self, store):
        self.connection = store.connection
        self.get_job = store.get_job


def stopped(store, job_id):
    """Evidence to stop prompting, never a claim that a delivery succeeded."""
    return bool(store.connection.execute("""
        SELECT 1 FROM source_history WHERE job_id=? AND action='manual_skip'
        UNION ALL SELECT 1 FROM replies WHERE job_id=? AND (direction='outbound' OR id_origin='application_status')
        UNION ALL SELECT 1 FROM deliveries WHERE job_id=? AND reason_code IN ('job_closed','job_unavailable')
        UNION ALL SELECT 1 FROM delivery_attempts WHERE job_id=?
        UNION ALL SELECT 1 FROM delivery_queue WHERE job_id=? AND
            (status IN ('sent','unverified') OR attempted_at IS NOT NULL OR
             reason_code IN ('job_closed','job_unavailable','already_applied'))
        LIMIT 1""", (job_id,)*5).fetchone())
