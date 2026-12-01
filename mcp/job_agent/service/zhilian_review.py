"""Explicit exact-job review under an operations suspension, never a risk bypass."""
from contextlib import closing
from pathlib import Path
from job_agent.store.reconciliation import candidates, connect
from job_agent.service.reconcile import artifact, write_artifact, wait_platform
from job_agent.browser.ego import EgoBrowser
from job_agent.platforms.reconciliation import evidence

SPACE = 'job-agent 智联受保护复核'


def pause_token(db):
    row = db.execute("SELECT reason,paused_at FROM platform_pauses WHERE platform='zhilian'").fetchone()
    return list(row) if row else None


def review(database, output, job_ids, *, browser=None, read=None):
    if not job_ids or len(job_ids) > 20 or any(type(i) is not int or i < 1 for i in job_ids) or len(set(job_ids)) != len(job_ids):
        raise ValueError('Name 1..20 unique exact job IDs')
    database = Path(database)
    with wait_platform('zhilian', database.parent):
        with closing(connect(database)) as db:
            token = pause_token(db)
            if not token or token[0] != 'ops_deep_suspended':
                raise ValueError('Protected review requires an operations suspension, never original-site risk')
            jobs = [j for j in candidates(database, statuses=['unverified'], platforms=['zhilian']) if j['id'] in job_ids]
            if len(jobs) != len(job_ids) or any(j['reason_code'] != 'application_confirmed_greeting_unknown' for j in jobs):
                raise ValueError('Review requires current application-confirmed uncertain greetings')
            for j in jobs:
                j['greeting'] = db.execute('SELECT greeting FROM deliveries WHERE id=?', (j['latest_delivery_id'],)).fetchone()[0]
                if not j['greeting']:
                    raise ValueError('Exact expected greeting required')
        browser = browser or EgoBrowser(keepalive_seconds=0)
        if read is None:
            from job_agent.platforms.zhilian.protected_review import read_greeting_stamp
            read = read_greeting_stamp
        results = []
        try:
            for job in jobs:
                stamp = read(browser, SPACE, job)
                if stamp is None:
                    results.append(evidence('still_unknown', 'conversation_unavailable'))
                else:
                    if not job['attempted_at'] - 1 <= stamp <= job['attempted_at'] + 600:
                        raise ValueError('Greeting timestamp outside original attempt')
                    row = evidence('sent_confirmed', 'zhilian_outgoing_message', receipt_at=stamp)
                    row['evidence']['pause_token'] = token
                    results.append(row)
        finally:
            browser.shutdown(SPACE, finish=True)
        with closing(connect(database)) as db:
            if pause_token(db) != token:
                raise ValueError('Pause changed during review')
        report = artifact(jobs, results)
        write_artifact(output, report)
    return {'read_only': True, 'run_id': report['run_id'], 'counts': report['counts'], 'total': len(jobs)}
