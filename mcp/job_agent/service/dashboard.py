"""Offline dashboard projection. Never initialize storage, contact sites or notify."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import re
import os
import json
import sqlite3
import hashlib
from contextlib import closing
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

from job_agent.analytics import records_for, stages
from job_agent.config import job_agent_home, load_config
from job_agent.engine.models import PLATFORMS
from job_agent.engine.rate import daily_usage, operation_times
from job_agent.monitor.diagnostics import token
from job_agent.store.daily import DailyQueue
from job_agent.store.connections import read_connection
from job_agent.user_data import company_key
from job_agent.service import read_tools
from job_agent.service.heartbeat import problems


def stamp(value):
    """SQLite naive timestamps are UTC; invalid/absent dates stay unknown."""
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def dated_stages(store, events, records):
    """Attach first *known* stage timestamps; reuse funnel stage membership.

    A legacy snapshot's updated_at is not a send time. Only actual history,
    native receipts, inbound replies and explicit local events supply dates.
    """
    dates = {}

    def add(ident, stage, value):
        ident = str(ident)
        when = stamp(value)
        if when and stage in records.get(ident, {}).get('stages', set()):
            key = ident, stage
            dates[key] = min(dates.get(key, when), when)

    for row in store.list_deliveries():
        if row['status'] == 'sent' and row['kind'] != 'legacy_snapshot':
            add(row['job_id'], 'applied', row['created_at'])
    for row in store.list_replies():
        if row['direction'] == 'inbound' and row['id_origin'] != 'source_history':
            add(row['job_id'], 'replied', row['occurred_at'])
    for row in store.connection.execute('SELECT job_id,action,occurred_at FROM source_history'):
        stage_names = {'applied'} if row['action'] == 'sent' else {'replied'} if row['action'] in {'replied', 'resume_sent', 'needs_resume'} else set()
        for stage in stage_names:
            add(row['job_id'], stage, row['occurred_at'])
    for event in events:
        for stage in stages([event['event']]) & {'applied', 'replied'}:
            add(event['job_id'], stage, event.get('time'))
    return dates


def visible_platforms(config, funnel):
    """Enabled platforms plus any platform that already has data; disabled empty ones stay hidden."""
    enabled = [p for p in PLATFORMS if config.engine.platforms[p].enabled]
    return list(dict.fromkeys([*enabled, *(g['key'] for g in funnel['groups'])]))


def platform_states(store, config, home, now, *, funnel=None):
    runtime = store.latest_run('monitor') or {}
    state = store.monitor_state()
    rows = (runtime.get('result') or {}).get('platforms') or {}
    saved = runtime.get('platforms') or state
    tables = {r[0] for r in store.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    pauses = store.paused_platforms() if 'platform_pauses' in tables else {}
    result = []
    shown = set(visible_platforms(config, funnel if funnel is not None else read_tools.funnel_from_store(store, config, 'platform', 14)))
    for platform in PLATFORMS:
        if platform not in shown:
            continue
        settings = config.engine.platforms[platform]
        policy = settings.rate_policy()
        history = DailyQueue.attempt_times(store, platform) if 'delivery_attempts' in tables else []
        operations = [r[0] for r in store.connection.execute("SELECT at FROM operation_rate WHERE platform=? AND scope='delivery'", (platform,))] if 'operation_rate' in tables else []
        # Match the live limiter's reservations + earlier legacy attempt history.
        used = daily_usage(operation_times(operations, history), now.timestamp(), policy.timezone)
        row = rows.get(platform) or {}
        diagnostic = saved.get(platform) or {}
        status = token(row.get('status'), 'unknown')
        reason = token(row.get('reason_code') or diagnostic.get('reason_code'), 'unknown')
        pause = pauses.get(platform, '')
        if not pause and status in {'login_paused', 'login_required', 'risk_control_paused', 'platform_paused'}:
            pause = 'login_required' if status.startswith('login') else reason
        result.append(dict(platform=platform, enabled=settings.enabled, used=used,
            limit=policy.daily_limit, pause=token(pause, '') if pause else '',
            monitor_status=status, reason_code=reason,
            stage=token(row.get('stage') or diagnostic.get('stage'), 'unknown'),
            last_poll=stamp(row.get('at') or runtime.get('last_poll_at')),
            last_success=stamp(row.get('last_success_at') or diagnostic.get('last_success_at'))))
    return result


# Explicit position names take priority over domain keywords. Within each role,
# these title-only patterns are intentionally approximate and never use JD/model.
ROLE_RULES = (
    ('产品', r'产品经理|产品专员|产品负责人|product manager|product owner'),
    ('测试', r'测试|质量保障|质量工程|\bqa\b|\bsdet\b|test engineer'),
    ('运维', r'运维|\bsre\b|devops|系统管理员|infrastructure engineer'),
    ('AI 应用 / Agent / LLM', r'ai\s*应用|大模型(?:应用|开发|工程师)|智能体|\bagent\b|\bllm\b|\brag\b|ai\s*工程师'),
    ('算法', r'算法|机器学习|深度学习|模型训练|\bnlp\b|\bcv\b|machine learning|data scientist'),
    ('前端', r'前端|front[- ]?end'),
    ('客户端', r'客户端|移动端|安卓|鸿蒙|\bandroid\b|\bios\b|\bflutter\b|react native'),
    ('后端', r'后端|后台开发|服务端|back[- ]?end|java\s*开发|golang\s*开发|python\s*开发'),
)


def role_from_title(title):
    title = ' '.join(title.split())
    if not title:
        return '未知岗位'
    for role, pattern in ROLE_RULES:
        if re.search(pattern, title, re.IGNORECASE | re.ASCII):
            return role
    return '其他岗位'


def role_rates(jobs, records):
    """One rule-based role per applied job. Unmatched and blank titles stay counted."""
    groups = {}
    for job in jobs:
        stage = records[job['id']]['stages']
        if 'applied' not in stage:
            continue
        role = role_from_title(job['title'])
        counts = groups.setdefault(role, [0, 0])
        counts[0] += 1
        counts[1] += 'replied' in stage
    ordered = sorted(groups.items(), key=lambda item: (-item[1][0], item[0]))
    return [dict(role=role, applied=applied, replied=replied, rate=replied/applied)
            for role, (applied, replied) in ordered]


REJECTION_RULES = (
    ('experience', r'经验不足|经验.{0,8}(?:不符合|不匹配|差距)|工作年限不足'),
    ('education', r'(?:学历|学位|专业).{0,12}(?:不符合|不足|不匹配|不满足)'),
    ('position_filled', r'已招满|暂时不招|岗位已关闭|岗位取消|招聘暂停'),
    ('salary', r'(?:薪资|工资|预算).{0,12}(?:不匹配|不符合|超出|不足|偏高)'),
    ('location', r'(?:城市|地点|通勤|地区).{0,12}(?:不匹配|不符|太远|不合适)'),
)


def rejection_reason(body):
    # Match only bounded explicit reasons. Ambiguous/multiple reasons stay unknown.
    hits = [key for key, pattern in REJECTION_RULES if re.search(pattern, body[:2000])]
    return hits[0] if len(hits) == 1 else 'unknown'


def reply_details(store, config, jobs, records):
    from job_agent.ops.replies import pending, effective_category
    from job_agent.store.signals import invitations
    by_id = {int(j['id']): j for j in jobs}
    categories = {}
    complete_replies = set()
    rejection = {}
    for row in store.list_replies():
        jid = row['job_id']
        if jid not in by_id or row['direction'] != 'inbound' or row['id_origin'] != 'platform' or row['is_excerpt']:
            continue
        complete_replies.add(row['id'])
        category = effective_category(row) or 'unclassified'
        categories.setdefault(category, set()).add(jid)
        if category == 'rejection':
            when = stamp(row['occurred_at']) or datetime.min.replace(tzinfo=timezone.utc)
            key = (when, row['id'])
            if jid not in rejection or key > rejection[jid][0]:
                rejection[jid] = (key, rejection_reason(row['body']))
    for ident, record in records.items():
        if int(ident) in by_id and 'rejected' in record['stages']:
            rejection.setdefault(int(ident), (None, 'unknown'))
    pending_rows = pending(store, config, include_draft=False)
    pending_items = [dict(company=r['company'][:80], title=r['title'][:80], platform=r['platform'],
                          category=r['category'], excerpt=r['question'][:40], chat_url=r['chat_url'])
                     for r in pending_rows[:30]]
    latest = {}
    for row in invitations(store):
        # Persisted invitations need an actual complete inbound reply, not source-history placeholders.
        jid = row['job_id']
        if row['reply_id'] not in complete_replies:
            continue
        key = (stamp(row['occurred_at']) or datetime.min.replace(tzinfo=timezone.utc), row['reply_id'])
        if jid not in latest or key > latest[jid][0]:
            latest[jid] = (key, row)
    invitation_rows = [dict(company=r['company'][:80], title=r['title'][:80], platform=r['platform'],
                            time=stamp(r['occurred_at']), excerpt=r['body'][:40], chat_url=r['chat_url'],
                            time_text=r['time_text'][:40], form=token(r['form'], 'unknown'))
                       for _, r in sorted(latest.values(), key=lambda item: item[0], reverse=True)[:30]]
    return dict(categories={k: len(v) for k,v in categories.items()},
                rejections=dict(Counter(reason for _, reason in rejection.values())),
                pending_count=len(pending_rows), pending=pending_items,
                invitation_count=len(latest), invitations=invitation_rows)


def positive_number(value):
    return value if type(value) is int and 0 < value <= 2**31-1 else None


def ops_summary(store, config):
    """Explicit bounded projection; never serialize arbitrary repair state/config."""
    latest = store.latest_run('ops_check') or {}
    state = store.latest_run('ops_state') or {}
    items = list(state.get('items', {}).values())
    terminal = {'resolved', 'merged'}
    closed_prs = {positive_number(item.get('pr')) for item in items if item.get('phase') in terminal}
    tasks = []
    for item in items:
        if item.get('phase') in terminal:
            continue
        issue, pr = positive_number(item.get('issue')), positive_number(item.get('pr'))
        if issue or pr:
            tasks.append(dict(issue=issue, pr=pr, phase=token(item.get('phase'), 'unknown'), local_phase=None))
    by_pr = {r['pr']: r for r in tasks if r['pr']}
    for key, receipt in state.get('local_prs', {}).items():
        pr = positive_number(int(key)) if re.fullmatch(r'[1-9][0-9]{0,9}', key) else None
        if pr is None or pr in closed_prs or receipt.get('phase') in terminal:
            continue
        phase = token(receipt.get('phase'), 'unknown')
        if pr in by_pr:
            by_pr[pr]['local_phase'] = phase
        else:
            tasks.append(dict(issue=None, pr=pr, phase=None, local_phase=phase))
    tasks.sort(key=lambda r: (r['issue'] or 0, r['pr'] or 0), reverse=True)

    receipt = state.get('last_deployment') or {}
    sha = receipt.get('sha')
    deployed_at = stamp(receipt.get('deployed_at'))
    if isinstance(sha, str) and re.fullmatch(r'[a-f0-9]{40}', sha) and deployed_at and receipt.get('health')=='healthy':
        last_deployed = (deployed_at, sha)
    else:
        # Legacy states kept deployment times on mutable repair items only.
        deployed = []
        for item in items:
            sha = item.get('merge_sha')
            at = stamp(item.get('deployed_at'))
            if not isinstance(sha, str) or not re.fullmatch(r'[a-f0-9]{40}', sha) or not at:
                continue
            # An item can retain the previous deployed_at while a later merge is underway.
            merged_at = stamp(state.get('auto_merges', {}).get(sha, {}).get('merged_at'))
            if merged_at and merged_at > at:
                continue
            deployed.append((at, sha))
        last_deployed = max(deployed) if deployed else (None, None)
    counts = []
    for row in latest.get('platforms', [])[:len(PLATFORMS)]:
        if row.get('platform') not in PLATFORMS:
            continue
        counts.append(dict(platform=row['platform'], **{k: row[k] if type(row.get(k)) is int and row[k]>=0 else None
                                                        for k in ('sent','unknown','failed')}))
    from job_agent.ops.incidents import rows
    return dict(incidents=rows(state,opened=True),enabled=config.ops.enabled, auto_merge=config.ops.auto_merge,
                check_time=stamp(latest.get('started_at')),
                deployment=token(latest.get('deployment_health'), 'unknown'),
                deployed_at=last_deployed[0], deployed_sha=last_deployed[1],
                database=('ok' if latest.get('database_check')=='ok' else 'failed') if latest.get('database_check') else 'unknown',
                counts=counts, tasks=tasks[:10], task_count=len(tasks),
                problems=[dict(platform=token(p.get('platform'), 'unknown'), reason=token(p.get('reason_code'), 'unknown'),
                               count=p['count'] if type(p.get('count')) is int else 0,
                               user_required=p.get('user_required') is True)
                          for p in latest.get('problems', [])[:30]],
                phases=dict(Counter(token(item.get('phase'), 'unknown') for item in items)))


def tailor_summaries(home):
    """Never import LangGraph, initialize/migrate state or open a writable connection."""
    path = Path(home)/'tailor-state/state.sqlite3'
    if not path.is_file():
        return []
    try:
        with closing(read_connection(path)) as db:
            db.execute('BEGIN')
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'tailor_summaries' in tables:
                rows = [json.loads(r[0]) for r in db.execute('SELECT summary_json FROM tailor_summaries ORDER BY rowid DESC')]
            else:
                from job_agent.service.tailor import project_run
                rows = [project_run(ident, json.loads(initial)) for ident, initial in
                        db.execute('SELECT id,initial_json FROM tailor_runs ORDER BY rowid DESC')]
            rows.sort(key=lambda r: r.get('tier') != 'S')
            for row in rows:
                pdf = Path(row.get('pdf_path') or '')
                try:
                    row['pdf_ready'] = (pdf.name == 'target.pdf' and not pdf.is_symlink() and pdf.is_file()
                                        and hashlib.sha256(pdf.read_bytes()).hexdigest() == row.get('pdf_sha256'))
                except OSError:
                    row['pdf_ready'] = False
            return rows
    except (sqlite3.Error, ValueError, TypeError, OSError):
        return []


def collect(store, config, home, *, now=None):
    now = now or datetime.now(timezone.utc)
    zone = ZoneInfo(config.engine.timezone)
    today = now.astimezone(zone).date()
    jobs, events = read_tools.funnel_population(store)
    funnel = read_tools.funnel_from_store(store, config, 'platform', 14, population=(jobs, events))
    by_id = {j['id']: j for j in jobs}
    records = records_for(jobs, events)
    dates = dated_stages(store, events, records)
    platforms = visible_platforms(config, funnel)
    counts = Counter((when.astimezone(zone).date(), records[ident].get('platform', 'unknown'), stage)
                     for (ident, stage), when in dates.items())
    trend = [dict(date=(today-timedelta(days=n)).isoformat(), platform=p,
                  applied=counts[today-timedelta(days=n), p, 'applied'],
                  replied=counts[today-timedelta(days=n), p, 'replied'])
             for n in reversed(range(14)) for p in platforms]
    companies = {company_key(j['company']) for j in jobs if j['company'] and 'applied' in records[j['id']]['stages']}
    latest = {}
    for row in store.list_deliveries():
        if str(row['job_id']) in by_id:
            latest[str(row['job_id'])] = row
    deliveries = []
    for ident, record in records.items():
        if ident not in by_id or (ident not in latest and 'applied' not in record['stages']):
            continue
        job = by_id[ident]
        row = latest.get(ident, {})
        when = stamp(row.get('created_at')) if row.get('kind') != 'legacy_snapshot' else dates.get((ident, 'applied'))
        status = row.get('status') or job['status']
        if not row and status == 'pending' and 'applied' in record['stages']:
            status = 'recorded_applied'
        deliveries.append(dict(job=job, time=when or dates.get((ident, 'applied')), status=status))
    deliveries.sort(key=lambda r: r['time'] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    from job_agent.ops.replies import effective_category
    replies = [dict(job=by_id[str(r['job_id'])], time=stamp(r['occurred_at']),
                    category=(effective_category(r) if r['id_origin']=='platform' and not r['is_excerpt'] else r['classification']) or 'unclassified', excerpt=r['body'][:40],
                    chat_url=r['chat_url'], is_excerpt=bool(r['is_excerpt']))
               for r in store.list_replies() if str(r['job_id']) in by_id
               and r['direction'] == 'inbound' and r['id_origin'] != 'source_history']
    replies.sort(key=lambda r: r['time'] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    from job_agent.service.llm_usage import summary as llm_summary
    return dict(roles=role_rates(jobs, records), reply_details=reply_details(store, config, jobs, records),
        tailor_runs=tailor_summaries(home),
        ops=ops_summary(store, config), selection=funnel['own']['funnel'],
        llm_usage=llm_summary(config,now=now),funnel=funnel, greetings=funnel['greeting_stats'], companies=len(companies),
        today=sum(r['applied'] for r in trend if r['date'] == today.isoformat()),
        undated={s:sum(s in r['stages'] and (ident, s) not in dates for ident,r in records.items()) for s in ('applied', 'replied')},
        trend=trend, platforms=platform_states(store, config, home, now, funnel=funnel),
        heartbeat=problems(config, home, now.timestamp()), deliveries=deliveries[:50],
        replies=replies[:30], now=now.astimezone(zone), timezone=config.engine.timezone)


def generate(out=None, *, now=None, redact=False):
    """Write atomic offline HTML; redact=True masks identities, messages and links.

    Input connections use mode=ro only; even demo exports retain private permissions.
    """
    from job_agent.dashboard_html import render
    home = job_agent_home()
    path = Path(out).expanduser().absolute() if out is not None else home / 'dashboard.html'
    if path.suffix.lower() != '.html':
        raise ValueError('Dashboard output must end in .html')
    protected = [home / n for n in ('jobs.sqlite3', 'config.yaml', 'daily.yaml', 'tailor-state/state.sqlite3')]
    if any(path.resolve() == p.resolve() or (path.exists() and p.exists() and path.samefile(p)) for p in protected):
        raise ValueError('Dashboard output must differ from all inputs')
    config = load_config()
    with read_tools.snapshot() as store:
        document = render(collect(store, config, home, now=now), redact=redact)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.dashboard-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(document)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return str(path)
