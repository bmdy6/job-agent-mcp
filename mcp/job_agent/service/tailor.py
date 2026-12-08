"""Optional daily/monitor hooks. Fail closed for S jobs without blocking A jobs."""
import json
import time
from datetime import datetime


def route_jobs(jobs, config, *, client=None):
    if not jobs:
        return []
    results = [None] * len(jobs)
    ready = []
    for index, job in enumerate(jobs):
        if len((job.get('jd') or '').strip()) < 40:
            results[index] = {'job_id': job['id'], 'status': 'skipped', 'reason': 'missing_jd', 'deliverable': False}
        elif not config.tailor.enabled:
            results[index] = {'job_id': job['id'], 'status': 'disabled_held', 'deliverable': False}
        else:
            ready.append((index, job))
    if ready:
        from job_agent.tailor_graph import TailorWorkflow
        try:
            with TailorWorkflow(config, client=client) as flow:
                for index, job in ready:
                    try:
                        results[index] = flow.run(job, base_score=job.get('score_breakdown', {}).get('jd_score'))
                    except Exception:
                        pass
        except Exception:
            pass
        for index, job in ready:
            if results[index] is None:
                results[index] = {'job_id': job['id'], 'status': 'tailor_error_held', 'deliverable': False}
    return results


def resume_requests(store, config, *, platform=None, client=None):
    if not config.tailor.enabled or not config.tailor.trigger_on_resume_request:
        return []
    from job_agent.service.reply_classification import rule
    from job_agent.store.scoring import scores
    native = scores(store)
    jobs = {}
    for reply in store.list_replies():
        if reply['direction'] != 'inbound' or (platform is not None and reply.get('platform') != platform):
            continue
        if reply.get('id_origin') == 'application_status':
            continue
        category = reply.get('classification') or (rule(reply['body']) or {}).get('category')
        if category != 'resume_request':
            continue
        job = store.get_job(reply['job_id'])
        if not job or job.get('deleted_at'):
            continue
        try:
            stamp = datetime.fromisoformat(reply['occurred_at'].replace('Z', '+00:00'))
            options = config.engine.monitor.for_platform(job['platform'])
            if stamp.tzinfo is None or stamp.timestamp() < time.time()-options.backfill_hours*3600:
                continue
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
        if job['id'] in native:
            job['score_breakdown'] = {'jd_score': native[job['id']]['score']}
        jobs[job['id']] = job
    return route_jobs(list(jobs.values()), config, client=client)


def review_summary(store, config, job_id):
    """Safe local summary for an already-authorized reply notification channel."""
    if not config.tailor.enabled:
        return ''
    from job_agent.tailor_graph import TailorWorkflow
    try:
        with TailorWorkflow(config) as flow:
            run = next((r for r in flow.list() if r['job_id'] == job_id), None)
    except Exception:
        return '\n\n定制状态需在本地检查；没有发送简历或招呼语。'
    if not run:
        return ''
    return '\n\n定制待本人审核（未发送）：\n' + json.dumps(run, ensure_ascii=False)
