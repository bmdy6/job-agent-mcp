"""Optional daily/monitor hooks. Fail closed for S jobs without blocking A jobs."""
import json
import time
from contextlib import contextmanager
from datetime import datetime


def project_run(ident, state):
    """Small read-only projection, also usable for legacy initial_json without LangGraph."""
    job, tier, preview = (state.get(k, {}) for k in ('job', 'tiering', 'preview'))
    return dict(run_id=ident, job_id=job.get('id'),
        **{k: job.get(k, '') for k in ('platform', 'company', 'title', 'city', 'salary')},
        status=state.get('status', 'running'), tier=tier.get('tier'), tier_score=tier.get('tier_score'),
        match_points=preview.get('match_points', tier.get('match_points', [])),
        matched_facts=preview.get('matched_facts', 0), gaps_count=len(preview.get('gaps', [])),
        greeting_length=len(preview.get('greeting', '')), pdf_path=preview.get('artifacts', {}).get('pdf', ''),
        pdf_sha256=state.get('artifact_hashes', {}).get('pdf', ''),
        preview_png=preview.get('artifacts', {}).get('preview_png', ''))


def delivery_item(store, config, ident, state):
    """Validate the current owned job and prepare only the approved greeting."""
    from job_agent.engine.models import Job
    from job_agent.engine.resume_contract import resume_block_reason
    from job_agent.platforms.greeting import prepare_greeting, apply_hr_salutation, utf16_length
    from job_agent.platforms.spec import spec_for
    from importlib import import_module
    from urllib.parse import urlsplit
    source = state['job']
    row = store.get_job(source['id'])
    if not row or row['deleted_at'] or any(row[k] != source.get(k) for k in ('platform', 'platform_job_id', 'url')):
        raise ValueError('tailor_job_changed_requires_new_review')
    url = urlsplit(row['url'])
    if url.scheme not in {'http', 'https'} or not url.hostname or url.username or url.password:
        raise ValueError('tailor_valid_job_url_required')
    pages = import_module('job_agent.platforms.' + spec_for(row['platform']).module_dir + '.pages')
    site_id = (pages.job_id(row['url']) if hasattr(pages, 'job_id') else
               urlsplit(pages.clean_job_url(row['url'])).path.rsplit('/', 1)[-1].removesuffix('.html'))
    if site_id != row['platform_job_id']:
        raise ValueError('tailor_job_url_identity_mismatch')
    job = Job(row['platform'], row['platform_job_id'], row['url'])
    pcfg = config.engine.platforms[job.platform]
    if not pcfg.enabled or resume_block_reason(job.platform, pcfg):
        raise ValueError('tailor_platform_not_deliverable')
    if pcfg.attachment_name and job.platform != '51job':
        raise ValueError('tailor_platform_attachment_unverified')
    if store.history_blocked(row['id']) or store.duplicate_for(job, config.engine.cooldown):
        raise ValueError('tailor_history_or_company_cooldown_blocked')
    greeting = ''
    if pcfg.greeting_mode == 'send_message':
        greeting = prepare_greeting(job.platform, state['preview']['greeting'], pcfg.greeting_newline_separator,
            paragraph_separator=pcfg.greeting_paragraph_separator, greeting_mode=pcfg.greeting_mode)
        greeting = apply_hr_salutation(greeting, row['hr_name'], hr_title=row['hr_title'],
            max_length=pcfg.greeting_max_length, settings=config.greetings.salutation)
        if not greeting.strip() or utf16_length(greeting) > pcfg.greeting_max_length:
            raise ValueError('tailor_greeting_exceeds_platform_limit')
    elif pcfg.greeting_mode != 'none':
        raise ValueError('tailor_requires_send_message_or_none')
    metadata = dict(run_id=ident, job_id=row['id'], pdf_path=state['preview']['artifacts']['pdf'],
        pdf_sha256=state['artifact_hashes']['pdf'], pdf_delivery='manual_upload_required',
        tier_score=state['tiering']['tier_score'], match_points=state['tiering']['match_points'])
    return row, greeting, metadata


def delivery_preview(store, config, run_ids):
    from job_agent.tailor_graph import TailorWorkflow
    from job_agent.service.deliver import preview
    import shlex
    ids = list(dict.fromkeys(run_ids))
    if not ids:
        raise ValueError('tailor_run_ids_required')
    with TailorWorkflow(config) as flow, store.exclusive(), store.transaction():
        items, tailored = [], {}
        for ident in ids:
            flow.check_delivery_available(ident, store)
            state = flow.approved_for_delivery(ident)
            row, greeting, metadata = delivery_item(store, config, ident, state)
            key = row['platform'] + ':' + row['platform_job_id']
            if key in tailored:
                raise ValueError('tailor_batch_requires_unique_jobs')
            tailored[key] = dict(greeting=greeting, metadata=metadata)
            items.append({**{k: row[k] for k in ('platform', 'platform_job_id', 'url', 'company', 'title', 'city', 'salary')},
                          **metadata, 'greeting': greeting})
        result = json.loads(preview(store, config, job_ids=[i['job_id'] for i in items], tailored=tailored))
        token = result['token']
        # Link before committing the jobs batch. A crash can conservatively hold a
        # run, but cannot leave a deliverable batch without its duplicate guard.
        for ident in ids:
            flow.link_delivery(ident, token, store)
    return {**result, 'batch_token': token, 'jobs': items,
            'pdf_delivery': 'manual_upload_required',
            'notice': 'target.pdf 需本人手动上传；此批次不会上传定制 PDF，平台回执不证明该 PDF 已送达。',
            'confirm_command': 'job-agent tailor deliver --confirm ' + shlex.quote(token) + ' --database ' + shlex.quote(str(store.path))}


@contextmanager
def delivery_guard(store, config, token):
    """Even the ordinary confirm entry point must revalidate tailor batches."""
    metadata = store.get_batch(token)['greetings'].get('_tailor')
    if metadata is None:
        yield
        return
    from job_agent.tailor_graph import TailorWorkflow
    with TailorWorkflow(config) as flow:
        batch = store.get_batch(token)
        jobs = store.batch_jobs(token)
        if set(metadata) != {j.platform + ':' + j.job_id for j in jobs}:
            raise ValueError('tailor_batch_metadata_mismatch')
        for key, item in metadata.items():
            ident = item['run_id']
            link = flow.delivery_link(ident)
            if link != dict(batch_token=token, database_path=str(store.path), status='pending') or batch['status'] != 'pending':
                raise ValueError('tailor_batch_already_attempted_or_unlinked')
            row, greeting, expected = delivery_item(store, config, ident, flow.approved_for_delivery(ident))
            if (item != expected or key != row['platform'] + ':' + row['platform_job_id']
                    or next(j.url for j in jobs if j.platform + ':' + j.job_id == key) != row['url']
                    or batch['greetings'].get(key) != greeting):
                raise ValueError('tailor_batch_changed_requires_new_review')
        try:
            yield
        finally:
            if store.get_batch(token)['status'] != 'pending':
                records = {r.job: r for r in store.records()}
                for job in jobs:
                    item = metadata[job.platform + ':' + job.job_id]
                    delivered = records.get(job) and records[job].status.value == 'sent'
                    flow.delivery_result(item['run_id'], 'delivered' if delivered else 'attempted')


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
