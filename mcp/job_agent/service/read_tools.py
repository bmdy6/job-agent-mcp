"""Owned read tools use read-only snapshots and existing Store projections.

Application events append to source_history; reads never create or migrate a database.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3

from job_agent.config import load_config, job_agent_home
from job_agent.applications import SENT, REPLIED


from job_agent.store.readonly import ReadStore, snapshot


def jobs_from(store, job_id=None):
    from job_agent.store.scoring import scores
    if job_id is None:
        native_scores = scores(store)
        rows = store.list_jobs()
    else:
        from job_agent.store.scoring import trace
        row = store.get_job(job_id)
        if row is None or row['deleted_at'] is not None or str(row['id']) != str(job_id):
            return []
        rows = [row]
        native = trace(store, row['id'])
        native_scores = {row['id']: native} if native else {}
    deliveries = {}
    for row in store.list_deliveries(job_id):
        if row['kind'] in {'attempt', 'reconcile'}:
            deliveries[row['job_id']] = row
    queues = {r['job_id']: r for r in store.connection.execute(
        'SELECT * FROM delivery_queue' + (' WHERE job_id=?' if job_id is not None else ''),
        (job_id,) if job_id is not None else ())}
    replies = {}
    for row in store.list_replies(job_id):
        if row['direction'] == 'inbound':
            replies[row['job_id']] = row
    result = []
    batch_greetings = {}
    for row in rows:
        ident = row['id']
        native = native_scores.get(ident)
        status = 'scored' if native and row['legacy_status'] in {None,'pending'} else row['legacy_status'] or 'pending'
        if ident in deliveries:
            status = queues.get(ident, deliveries[ident])['status']
        elif ident in queues and row['legacy_status'] is None:
            status = queues[ident]['status']
        latest = deliveries.get(ident)
        if latest and latest['kind'] == 'reconcile':
            status = latest['reason_code']
        if (ident in replies and replies[ident]['id_origin'] != 'source_history'
                and status not in REPLIED | {'rejected'}):
            status = 'replied'
        job = {**row, 'id': str(ident), 'source_platform': row['platform'],
               'status': status, 'score': native['score'] if native else row['legacy_score'] if row['legacy_status'] else None,
               'score_reason': native['reason'] if native else row['legacy_score_reason'] or '', 'created_at': row['collected_at'],
               'experience': row['experience'], 'education': row['education'], 'recruitment_type': None}
        if ident in replies and replies[ident]['chat_url']:
            job['chat_url'] = replies[ident]['chat_url']
        if latest and latest.get('batch_id'):
            token = latest['batch_id']
            if token not in batch_greetings:
                batch = store.connection.execute('SELECT greetings_json FROM batches WHERE token=?', (token,)).fetchone()
                batch_greetings[token] = json.loads(batch[0]) if batch else {}
            trace = batch_greetings[token].get('_generation', {}).get(row['platform'] + ':' + row['platform_job_id'], {})
            # Historical batches without metadata remain unknown; never infer
            # their mode or copy from today's mutable configuration.
            fields = ('selected_variant', 'greeting_mode', 'platform_cap', 'fallback_reason',
                      'greeting_version', 'greeting_text_role', 'site_default_verified')
            if 'selected_variant' in trace:
                job['greeting_metadata'] = {key: trace[key] for key in fields if key in trace}
        result.append(job)
    return result


def events_from(store):
    return [json.loads(r['detail']) for r in store.connection.execute(
        "SELECT detail FROM source_history WHERE action='job_agent_application_event' ORDER BY occurred_at,source_key")]


def population():
    with snapshot() as store:
        return jobs_from(store), events_from(store)


def all_jobs():
    return population()[0]


def read_events():
    with snapshot() as store:
        return events_from(store)


def _monitor_tag(reply, groups, config):
    from job_agent.monitor.notification_groups import manifest
    outcomes = []
    for chunks in groups.values():
        if any(c['status'] != 'sent' for c in chunks):
            outcomes.append('unnotified')
            continue
        try:
            receipts = [json.loads(c['receipt'] or '{}') for c in chunks]
            declared = [r['reply_group'] for r in receipts if 'reply_group' in r]
            parts = [(c['title'], c['body'], c['url']) for c in chunks]
            indices = [c['dedupe_key'].rsplit(':', 2)[1] for c in chunks]
            if indices != [str(i) for i in range(len(chunks))] or (declared and declared != [manifest(parts)]):
                outcomes.append('unnotified')
                continue
        except (ValueError, TypeError):
            outcomes.append('unnotified')
            continue
        outcomes.append('suppressed' if any(c['error'] == 'telegram_topic_suppressed'
            or c['error'].startswith('merged_into:') for c in chunks) else 'notified')
    if 'notified' in outcomes:
        return 'notified'
    if outcomes:
        return 'suppressed' if all(t == 'suppressed' for t in outcomes) else 'unnotified'
    # Category filters do not create outbox rows. Reflect current policy without
    # inventing a historical delivery receipt or resolving any credentials.
    if config.notify.enabled:
        from job_agent.service.reply_classification import rule
        from job_agent.notification_topics import allowed
        channels = [c for c in config.notify.channels.values() if c.enabled]
        options = config.engine.monitor.for_platform(reply['platform'])
        category = reply['classification'] or (rule(reply['body']) or {}).get('category', 'other')
        is_status = reply['platform'] == '51job' and reply['id_origin'] == 'application_status'
        status_category = {'感兴趣':'interest', '邀面试':'interview', '不合适':'rejection', '不匹配':'rejection'}.get(
            reply['message_id'].rsplit(':', 1)[-1]) if is_status else None
        if channels and (not config.engine.monitor.enabled(reply['platform'])
                or (is_status and status_category is None and not options.notify.status_change)
                or not options.notify.allows(status_category or category)
                or not any(allowed(config.notify, c, 'reply') for c in channels)):
            return 'suppressed'
    return 'unnotified'


def replies(*, unnotified=False, platform=None, hours=168):
    """Local receipt labels and counts; never return message text or destinations."""
    from job_agent.monitor.receipts import digest
    config = load_config()
    with snapshot() as store:
        groups = {}
        for row in store.notifications():
            if row['kind'] == 'reply':
                groups.setdefault(row['dedupe_key'].rsplit(':', 2)[0], {}).setdefault(row['channel'], []).append(row)
        items = []
        for row in store.list_replies():
            if row['direction'] != 'inbound':
                continue
            prefix = 'reply:reply:' + digest(row['platform'], row['message_id'])
            tag = _monitor_tag(row, groups.get(prefix, {}), config)
            items.append({**{k: row[k] for k in ('id', 'job_id', 'platform', 'occurred_at', 'classification')},
                          'monitor_tag': tag})
        platforms = set(config.engine.monitor.platforms) | {r['platform'] for r in items}
        platforms.update(r[0] for r in store.connection.execute('SELECT DISTINCT platform FROM monitor_conversations'))
        summary = {}
        for name in sorted(platforms):
            conversations = store.monitor_conversations(name)
            inbound = [r for r in items if r['platform'] == name]
            summary[name] = dict(conversations=len(conversations),
                unread=sum(r['unread_count'] for r in conversations.values()), ingested=len(inbound),
                notified=sum(r['monitor_tag'] == 'notified' for r in inbound),
                pending_catchup=len(store.monitor_missing_conversations(name, hours)))
    items = [r for r in items if (platform is None or r['platform'] == platform)
             and (not unnotified or r['monitor_tag'] == 'unnotified')]
    return dict(items=items, total=len(items), monitored_summary=summary)


def get_job(job_id):
    with snapshot() as store:
        job = next(iter(jobs_from(store, job_id)), None)
    if job is None:
        raise ValueError('Own job not found: '+str(job_id))
    return job


def salary_range(value):
    from job_agent.collect.filters import salary_lower_k
    text = value or ''
    lower = salary_lower_k(text)
    if lower is None:
        return None
    match = re.search(r'(\d+(?:\.\d+)?)\s*[-~～—–至]\s*(\d+(?:\.\d+)?)', text)
    upper = salary_lower_k(text[:match.start()] + match[2] + text[match.end():]) if match else lower
    return lower, upper



def search_jobs(*, query: str = "", cities: list[str] | None = None,
                platforms: list[str] | None = None, statuses: list[str] | None = None,
                salary_min: float | None = None, salary_max: float | None = None,
                min_score: float | None = None, sort_by: str = "created_at",
                limit: int = 15, offset: int = 0) -> dict:
    from job_agent.user_data import company_key
    blocked = {company_key(c) for c in preferences()['blocked_companies']}
    jobs = [j for j in all_jobs() if not j['company'] or company_key(j['company']) not in blocked]
    for values, field in [(cities, 'city'), (platforms, 'source_platform'), (statuses, 'status')]:
        if values:
            jobs = [j for j in jobs if j[field] in values]
    query = query.casefold()
    jobs = [j for j in jobs if query in '\n'.join(str(j.get(k) or '') for k in ('title','company','jd')).casefold()]
    for bound, index, op in [(salary_min,1,lambda a,b:a>=b), (salary_max,0,lambda a,b:a<=b)]:
        if bound is not None:
            jobs = [j for j in jobs if (span := salary_range(j['salary'])) and op(span[index],bound)]
    if min_score is not None:
        jobs = [j for j in jobs if j['score'] is not None and j['score'] >= min_score]
    def key(j):
        value = ((salary_range(j['salary']) or (None,None))[1] if sort_by=='salary' else j.get(sort_by))
        return (value not in (None, ''), value if value not in (None, '') else ('' if sort_by=='created_at' else 0), int(j['id']))
    jobs.sort(key=key, reverse=True)
    return {'items': jobs[offset:offset+limit], 'total':len(jobs), 'limit':limit, 'offset':offset}


def search(params):
    """Compatibility adapter for the old internal URL read interface."""
    one = lambda key, default=None: params.get(key, [default])[0]
    number = lambda key: float(one(key)) if params.get(key) else None
    return search_jobs(query=one('q', ''), cities=params.get('city'),
                       platforms=params.get('source_platform'), statuses=params.get('status'),
                       salary_min=number('salary_min'), salary_max=number('salary_max'),
                       min_score=number('min_score'), sort_by=one('sort_by', 'created_at'),
                       limit=int(one('limit', 15)), offset=int(one('offset', 0)))


def preferences():
    config = load_config()
    from job_agent.config.collect import CollectSettings
    collect = CollectSettings.model_validate(config.collect) if isinstance(config.collect, dict) else config.collect
    return {'keywords': config.directions or collect.keywords, 'cities': config.cities or collect.cities,
            'platforms': config.platforms or [p for p,s in collect.platforms.items() if s.enabled],
            'salary': {'min': collect.filters.salary_min_k},
            'blocked_companies': collect.filters.blocked_companies,
            'deal_breakers': collect.filters.title_exclude + collect.filters.company_exclude,
            'jd_deal_breakers': []}


def status():
    config = load_config()
    from job_agent.store.state import snapshot as state_snapshot
    states = []
    with state_snapshot() as store:
        if store and store.schema_version >= 7:
            states = [{**state, 'mode': name} for name in ('delivery','monitor','scoring')
                      if (state := store.worker_state(name))]
    active = next((s for s in states if s.get('status') in {'running','stopping'}), None)
    from job_agent.service.scoring import setup_checks as scoring_checks
    ready = scoring_checks()
    return {'preferences':preferences(), 'job_agent':config.model_dump(), 'ai_configured':all(c['ok'] for c in ready.values()),
            'task':active, 'last_task':next((s for s in reversed(states) if s is not active),None),
            'backend':'own', 'daily':daily_status()}


def daily_status():
    from job_agent.store.state import read_run
    from job_agent.service.heartbeat import daily_progress
    from job_agent.config import job_agent_home
    report=read_run('daily') or {}
    if report:
        report['last_business_progress_at']=daily_progress(job_agent_home(),report) or None
    return report


def append_event(record):
    from job_agent.store.readonly import append_application_event
    return append_application_event(record)


def funnel_population(store):
    """Canonical jobs/events, including observed invitation cohorts."""
    jobs, events = jobs_from(store), events_from(store)
    from job_agent.store.signals import cohorts
    cohort_rows = cohorts(store)
    versions = {str(r['job_id']): r['greeting_version'] for r in cohort_rows}
    for j in jobs:
        j['greeting_version'] = versions.get(j['id'], 'unknown')
    for item in cohort_rows:
        if item['interview_invited']:
            events.append({'job_id':str(item['job_id']),'event':'interview_invited','platform':item['platform']})
    return jobs, events


def funnel_stats(group_by='platform', days=None):
    with snapshot() as store:
        return funnel_from_store(store, load_config(), group_by, days)


def funnel_from_store(store, config, group_by='platform', days=None, *, population=None):
    """The funnel_stats projection on an existing read-only snapshot."""
    from job_agent.analytics import merged_stats
    jobs, events = population if population is not None else funnel_population(store)
    upstream = store.funnel_stats()  # exact import-compatible early stages
    from job_agent.store.scoring import scores
    upstream['AI评分'] += len(scores(store))
    upstream['采集总数'] = len(jobs)
    upstream['初筛通过'] += sum(j['legacy_status'] is None for j in jobs)
    upstream['发送'] = sum(j['status'] in SENT for j in jobs)
    upstream['回复'] = sum(j['status'] in REPLIED for j in jobs)
    upstream['拒绝'] = sum(j['status']=='rejected' for j in jobs)
    cutoff = (datetime.now(timezone.utc)-timedelta(days=(days or config.analytics.activity_days)-1)).date().isoformat()
    history = store.connection.execute('SELECT occurred_at,action FROM source_history').fetchall()
    activity = Counter((r['occurred_at'][:10],r['action']) for r in history if r['occurred_at'][:10]>=cutoff)
    from job_agent.store.signals import greeting_statistics
    result = merged_stats(dict(Counter(j['status'] for j in jobs)), {'funnel':upstream},
        [{'day':day,'action':action,'cnt':n} for (day,action),n in sorted(activity.items())],
        events,jobs,group_by,config.analytics.score_bands)
    evidence = greeting_statistics(store,min_samples=config.analytics.greeting_min_samples)
    from job_agent.store.reporting import daily_trends
    from zoneinfo import ZoneInfo
    trend_cutoff=(datetime.now(ZoneInfo(config.engine.timezone))-timedelta(days=(days or config.analytics.activity_days)-1)).date().isoformat()
    result['daily_trends'] = daily_trends(store.connection,config,cutoff=trend_cutoff)
    from job_agent.service.llm_usage import summary as llm_summary
    result['llm_usage'] = llm_summary(config)
    result['greeting_stats'] = evidence
    result['observed_conversion'] = evidence['total']
    result.update(backend='own',as_of=datetime.now(timezone.utc).isoformat(),
                  semantics='Unique owned job IDs; imported state plus native delivery/reply state and SQLite application events. 发送 counts workflow actions, not necessarily formal applications or attachments. See resume_delivery_status for Liepin/51job evidence. days affects activity and daily_trends only.')
    return result


def setup_checks(*, live_probe=False, platforms=None):
    from job_agent.browser.ego import EgoBrowser
    from shutil import which
    from job_agent.platforms.spec import spec_for
    config = load_config()
    browser=EgoBrowser(keepalive_seconds=0,human_input=config.browser.human_input)
    checks = {'engine': {'ok':True, 'backend':'own'},
              'ego': {'ok':bool(which(browser.executable)), 'executable':browser.executable}}
    try:
        with snapshot() as store:
            checks['database'] = {'ok':store.connection.execute('PRAGMA quick_check').fetchone()[0]=='ok'}
    except (sqlite3.Error, ValueError, OSError) as exc:
        checks['database'] = {'ok':False,'reason':type(exc).__name__}
    # Delivery/monitor spaces are checked when those engines start; session
    # checks below only open temporary pages in the configured collection space.
    checks['ego_spaces'] = {'ok':False, 'verified':False, 'required':False, 'status':'not_checked',
        'names':[config.engine.task_space_name,config.engine.monitor.task_space_name],
        'reason':'本检查不验证投递/监听空间所有权，需相应引擎预检确认；登录预检使用采集空间'}
    from job_agent.platforms.session import check_session
    selected=[p for p in config.engine.platforms if config.engine.platforms[p].enabled
              or (p in config.collect.platforms and config.collect.platforms[p].enabled)]
    monitoring=config.engine.monitor.platforms if 'monitor' in config.engine.model_fields_set else []
    selected=list(dict.fromkeys(selected+monitoring))
    if live_probe:
        if not platforms or any(p not in config.engine.platforms for p in platforms):
            raise ValueError('Live probe requires explicit supported platforms')
        selected=list(dict.fromkeys(platforms))
    login_required=[p for p in selected if spec_for(p).collection_requires_login
                    or config.engine.platforms[p].enabled or p in monitoring]
    checks['ego']['required']=bool(selected)
    sessions={}
    try:
        # Missing CLI is a normal offline setup state, not a reason to launch a browser.
        for platform in selected:
            if platform not in login_required:
                sessions[platform]={'platform':platform,'ok':False,'required':False,
                    'verified':False,'status':'not_applicable','reason':'anonymous_public_collection'}
                continue
            if not live_probe or not checks['ego']['ok']:
                sessions[platform]={'platform':platform,'ok':False,'required':True,
                    'verified':False,'status':'not_checked','reason':'live_probe_required' if checks['ego']['ok'] else 'ego_cli_unavailable'}
                continue
            try:
                sessions[platform]=check_session(browser,platform,config.collect.task_space_name,expected_account_type=config.engine.platforms[platform].expected_account_type).as_dict()
            except Exception as exc:
                sessions[platform]={'platform':platform,'ok':False,'reason':getattr(exc,'code','session_unknown')}
                from job_agent.browser.base import SpaceUnavailable
                if isinstance(exc,SpaceUnavailable):
                    for pending in login_required:
                        sessions.setdefault(pending, {'platform':pending,'ok':False,'required':True,
                            'verified':False,'status':'not_checked','reason':'task_space'})
                    break
    finally:
        if live_probe:
            browser.shutdown(config.collect.task_space_name)
    from job_agent.platforms.spec import SAFE_DAILY_CAPS
    warnings=[]
    for platform, cap in SAFE_DAILY_CAPS.items():
        options=config.engine.platforms[platform]
        for field, value in [('daily_limit',options.daily_limit),('rate.daily_limit',options.rate_policy().daily_limit)]:
            if value is not None and value>cap:
                warnings.append(f'{platform} {field}={value} 超过项目参考值 {cap}，非平台官方额度')
    checks['platform_limits']={'ok':not warnings,'required':False,'warnings':warnings}
    for platform, result in sessions.items():
        result.setdefault('required',platform in login_required)
        result.setdefault('verified', result['ok'] or result.get('reason') in {
            'login_required', 'risk_control', 'unexpected_redirect', 'account_type'})
        result.setdefault('status','passed' if result['ok'] else 'failed')
    checks['platform_sessions']={'ok':bool(login_required) and all(sessions[p]['ok'] for p in login_required),
                                 'required':bool(login_required),'platforms':sessions,
                                 'verified':bool(login_required) and all(sessions[p]['verified'] for p in login_required)}
    if not login_required:
        checks['platform_sessions']['status']='not_applicable'
    else:
        checks['platform_sessions']['status']=('not_checked' if not live_probe or not checks['ego']['ok'] else
            'passed' if checks['platform_sessions']['ok'] else 'failed')
    budget_warnings=config.collect.budget_warnings()
    checks['collection_budget']={'ok':not budget_warnings,'required':False,'warnings':budget_warnings}
    fit_warnings=[]
    c_fit=config.collect.filters.fit
    e_fit=config.engine.fit
    if c_fit is not None or e_fit is not None:
        if c_fit is None or e_fit is None:
            fit_warnings.append('collect.filters.fit 与 engine.fit 仅配置了一侧，可能导致采集与投递筛选不一致')
        else:
            for field in ('allowed_cities','require_weekends','exclude_from_years'):
                cv,ev=getattr(c_fit,field),getattr(e_fit,field)
                if cv!=ev:
                    fit_warnings.append(f'fit.{field} 漂移：collect={cv!r} != engine={ev!r}')
    if fit_warnings:
        checks['fit_sync']={'ok':False,'required':False,'warnings':fit_warnings}
    from job_agent.service.scoring import setup_checks as scoring_checks
    checks.update(scoring_checks())
    daily=daily_status()
    checks['daily_last_run']={'ok':bool(daily) and daily.get('status')!='failed','required':False,
        'verified':bool(daily),'status':daily.get('status') or 'not_checked',
        **{k:daily[k] for k in ('status','run_id','reason_code','error_type','error_message','platform','stage','frames','finished_at','last_failure') if k in daily}}
    from job_agent.store.state import read_run
    runtime = read_run('monitor') or {}
    unhealthy=any(s.get('count') or s.get('busy_starved') for s in runtime.get('platforms', {}).values())
    checks['monitor_diagnostics'] = {'ok': bool(runtime) and not unhealthy,
                                     'required':False,'verified':bool(runtime),
                                     'status':('not_checked' if not runtime else
                                         'failed' if unhealthy else 'passed'),
                                     'platforms': runtime.get('platforms', {}),
                                     'last_poll_at': runtime.get('last_poll_at'),
                                     'deployment': runtime.get('deployment')}
    return checks
