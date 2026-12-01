"""Deterministic checks over schema v7 and allowlisted diagnostic log fields."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
from zoneinfo import ZoneInfo
from job_agent.config.ops import reason_class
from job_agent.textfmt import table
from job_agent.platforms.spec import PLATFORM_LABELS


def epoch(value):
    if isinstance(value,(float,int)):
        return float(value)
    try:
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError,TypeError,AttributeError,OverflowError):
        return None


def token(value, default='unknown'):
    return value if isinstance(value,str) and re.fullmatch(r'[a-zA-Z0-9_.:-]{1,120}',value) else default


def location(value):
    # Only code-relative Python locations are public evidence. Never export arbitrary log text.
    if isinstance(value,str) and re.fullmatch(r'(?:mcp/job_agent/|job_agent/|scripts/)[A-Za-z0-9_/.-]+\.py(?::\d{1,7})?',value) and '..' not in value:
        return value.split(':')[0]  # Stable fingerprint across line-number changes.
    return 'unknown'


def run_platform(kind, data, code):
    # Older daily summaries kept the aggregate reason but only named its source
    # inside collection.platforms. An exception or a batch error can also end a run.
    if (kind != 'daily' or 'platform' in data or data.get('status') != 'failed'
            or data.get('stage') not in (None, 'collection')
            or data.get('error') or data.get('error_type') or data.get('errors')):
        return token(data.get('platform'), 'all')
    collection = data.get('collection')
    platforms = collection.get('platforms') if isinstance(collection, dict) else None
    if isinstance(platforms, dict):
        matches = [p for p, stats in platforms.items() if isinstance(stats, dict) and stats.get('error') == code]
        if len(matches) == 1 and matches[0] in PLATFORM_LABELS:
            return matches[0]
    return 'all'


def problem(platform, reason, where, count=1, *, run_id='', user=False):
    platform=token(platform); reason=token(reason); where=location(where)
    fingerprint=hashlib.sha256(f'{platform}\x1f{reason}\x1f{where}'.encode()).hexdigest()[:24]
    return dict(fingerprint=fingerprint,platform=platform,reason_code=reason,location=where,
                count=count,run_id=token(run_id,''),user_required=user)


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError,ValueError):
        return default


def diagnostics(home, since, until):
    """Bounded JSON-line extract. HR text/URLs/secrets and freeform errors are discarded."""
    result=[]
    paths=sorted((Path(home)/'logs').glob('*.log*'))[-30:]
    for path in paths:
        try:
            with path.open('rb') as stream:
                stream.seek(max(0,path.stat().st_size-1_000_000))
                lines=stream.read(1_000_000).decode('utf-8',errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                data=json.loads(line[line.index('{'):])
            except (ValueError,TypeError):
                continue
            if not isinstance(data,dict): continue
            if not (data.get('reason_code') or data.get('error_type') or data.get('error')): continue
            stamp=epoch(data.get('time') or data.get('timestamp'))
            if stamp is None:
                # Existing logging prefix is local wall clock, with milliseconds.
                try:
                    stamp=datetime.strptime(line[:23],'%Y-%m-%d %H:%M:%S,%f').timestamp()
                except ValueError:
                    continue
            if not since<=stamp<=until: continue
            frames=data.get('frames') or []
            where=data.get('location') or (frames[-1] if isinstance(frames,list) and frames else '')
            result.append((token(data.get('platform'),'all'),token(data.get('reason_code') or data.get('error_type')),
                           location(where),token(data.get('run_id'),''),stamp))
    return result


from job_agent.store.ops import deployment_health


def collect(store, config, home, at, *, since=None, free_mb=None):
    rules=config.ops.rules
    zone=ZoneInfo(config.engine.timezone)
    local=datetime.fromtimestamp(at,zone); day=local.date()
    midnight=datetime.combine(day,datetime.min.time(),zone).timestamp()
    since=midnight if since is None else since
    due=local.strftime('%H:%M')>=rules.zero_success_after and local.weekday()<5
    deliveries=store.list_deliveries()
    jobs={j['id']:j for j in store.list_jobs(include_deleted=True)}
    found=[]; counts={}; raw=[]
    latest={}
    for d in deliveries:
        stamp=epoch(d['created_at'])
        if stamp is not None and stamp<=at: latest[d['job_id']]=d['id']
    for d in deliveries:
        stamp=epoch(d['created_at'])
        if stamp is None or stamp>at: continue
        # Each job counts once by its latest row; the pre-send interrupted marker is superseded
        # by the final outcome and must not be reported as a problem.
        current=latest.get(d['job_id'])==d['id']
        p=jobs.get(d['job_id'],{}).get('platform','unknown')
        if since<=stamp and d['reason_code'] and (current or d['reason_code']!='interrupted'):
            raw.append((p,token(d['reason_code']),f'mcp/job_agent/platforms/{p}/apply.py','',stamp))
        if current and datetime.fromtimestamp(stamp,zone).date()==day:
            counts.setdefault(p,Counter())[d['status']]+=1
    rows=[]
    for p in PLATFORM_LABELS:
        enabled=bool(config.engine.platforms.get(p) and config.engine.platforms[p].enabled)
        c=counts.get(p,Counter())
        rows.append(dict(platform=p,enabled=enabled,sent=c['sent'],unknown=c['unverified'],
            failed=c['failed'],attempts=sum(c[k] for k in ('sent','unverified','failed')),
            disabled_reason='' if enabled else config.ops.disabled_reasons.get(p,'配置未开启')))
        if not enabled or not due: continue
        if not rows[-1]['attempts']:
            found.append(problem(p,'no_attempt','mcp/job_agent/service/daily.py'))
        if not c['sent']:
            found.append(problem(p,'zero_success','mcp/job_agent/service/daily.py'))
        days=[]; cursor=day
        while len(days)<rules.zero_success_workdays:
            if cursor.weekday()<5: days.append(cursor)
            cursor-=timedelta(days=1)
        successes={datetime.fromtimestamp(epoch(d['created_at']),zone).date() for d in deliveries
            if d['status']=='sent' and epoch(d['created_at']) is not None
            and jobs.get(d['job_id'],{}).get('platform')==p and epoch(d['created_at'])<=at}
        if not successes.intersection(days):
            found.append(problem(p,'coverage_gap','mcp/job_agent/service/daily.py',len(days)))
    monitor=store.latest_run('monitor') or {}
    from job_agent.config.monitor import in_hours, window_start
    policy=config.engine.monitor
    if in_hours(policy.allowed_hours,at,config.engine.timezone):
        opened=window_start(policy.allowed_hours,at,config.engine.timezone)
        last_poll=epoch(monitor.get('last_poll_at')) or epoch(monitor.get('started_at')) or 0
        if at-max(last_poll,opened)>config.observability.heartbeat_stale_polls*policy.interval_minutes*60:
            found.append(problem('all','monitor_stale','mcp/job_agent/monitor/runtime.py'))
    for p,row in monitor.get('platforms',{}).items():
        if row.get('count',0)>=rules.monitor_failures:
            code=row.get('reason_code') or 'monitor_failures'
            if reason_class(rules,code)!='expected':
                found.append(problem(p,code,'mcp/job_agent/monitor/poller.py',row['count'],user=reason_class(rules,code)=='user_required'))
    heartbeat=store.connection.execute("SELECT updated_at FROM runs WHERE kind='heartbeat' ORDER BY updated_at DESC LIMIT 1").fetchone()
    last=epoch(heartbeat[0]) if heartbeat else None
    if last is None or at-last>rules.heartbeat_stale_minutes*60:
        found.append(problem('all','heartbeat_stale','mcp/job_agent/service/heartbeat.py'))
    daily=store.latest_run('daily') or {}
    progress=max([epoch(daily.get(k)) or 0 for k in ('last_progress_at','started_at')]+[epoch(v) or 0 for v in store.latest_business_progress()])
    if config.daily.enabled and local.weekday()<5:
        scheduled=local.replace(hour=config.daily.hour,minute=config.daily.minute,second=0,microsecond=0).timestamp()
        if (epoch(daily.get('next_resume_at')) or 0)<=at and at>scheduled+rules.daily_stale_minutes*60 and (
                not daily or (epoch(daily.get('started_at')) or 0)<midnight
                or daily.get('status')!='completed' and at-progress>rules.daily_stale_minutes*60):
            found.append(problem('all','daily_stale','mcp/job_agent/service/daily.py',run_id=daily.get('run_id','')))
    free_mb=shutil.disk_usage(home).free//(1024*1024) if free_mb is None else free_mb
    if free_mb<rules.disk_free_mb:
        found.append(problem('all','disk_low','mcp/job_agent/ops/check.py'))
    health=deployment_health(home)
    if health=='failed': found.append(problem('all','deployment_unhealthy','scripts/deploy.py'))
    alerts=[]
    previous=store.latest_run('ops_check') or {}
    watermark=previous.get('alert_watermark',0)
    max_alert=watermark
    for row in store.connection.execute("SELECT * FROM notifications WHERE kind='alert' ORDER BY id"):
        stamp=epoch(row['created_at'])
        if stamp is None or not since<=stamp<=at: continue
        meta=read_receipt(row['receipt'])
        safe=dict(id=row['id'],platform=token(meta.get('platform'),'all'),reason_code=token(meta.get('reason_code')),
                  status=row['status'])
        max_alert=max(max_alert,row['id'])
        if row['id']>watermark: alerts.append(safe)
        raw.append((safe['platform'],safe['reason_code'],location(meta.get('location')),'',stamp))
    for row in store.connection.execute("SELECT * FROM notifications WHERE status='failed' AND kind<>'ops'"):
        stamp=epoch(row['created_at'])
        if stamp is not None and since<=stamp<=at:
            meta=read_receipt(row['receipt'])
            raw.append((token(meta.get('platform'),'all'),'notification_failed','mcp/job_agent/notify.py','',stamp))
    raw.extend(diagnostics(home,since,at))
    # Include persisted worker errors even below actionable reporting thresholds.
    for row in store.connection.execute("SELECT run_id,kind,reason,summary,updated_at FROM runs WHERE kind NOT LIKE 'ops_%'"):
        data=read_receipt(row['summary'])
        code=data.get('reason_code') or row['reason']
        stamp=epoch(data.get('finished_at')) or epoch(data.get('last_failure_at')) or epoch(row['updated_at'])
        if code and stamp is not None and since<=stamp<=at:
            raw.append((run_platform(row['kind'], data, code),token(code),location(data.get('location')),token(row['run_id'],''),stamp))
    for p,row in monitor.get('platforms',{}).items():
        code=row.get('reason_code')
        failure=row.get('last_failure') or {}
        stamp=epoch(failure.get('at'))
        if code and stamp is not None and since<=stamp<=at:
            raw.append((p,token(code),'mcp/job_agent/monitor/poller.py','',stamp))
    all_grouped={}
    for p,code,where,rid,stamp in raw:
        if code in ('none','ok','sent','success','completed'): continue
        entry=all_grouped.setdefault((p,code,where),dict(count=0,run_id=rid,last_seen=stamp))
        entry['count']+=1; entry['last_seen']=max(entry['last_seen'],stamp)
    ledger=[]
    for (p,code,where),entry in all_grouped.items():
        f=problem(p,code,where,entry['count'],run_id=entry['run_id'],user=reason_class(rules,code)=='user_required')
        f.update(last_seen=entry['last_seen'],source_window=day.isoformat())
        ledger.append(f)
    for f in found:
        if not any(v['fingerprint']==f['fingerprint'] for v in ledger):
            ledger.append(dict(f,last_seen=at,source_window=day.isoformat()))
    grouped={}
    for p,code,where,rid,stamp in raw:
        if reason_class(rules,code) not in ('actionable','user_required'): continue
        key=(p,code,where)
        entry=grouped.setdefault(key,dict(count=0,run_id=rid,last_seen=stamp)); entry['count']+=1
        entry['last_seen']=max(entry['last_seen'],stamp)
    for (p,code,where),entry in grouped.items():
        if entry['count']>=rules.reason_daily_count:
            finding=problem(p,code,where,entry['count'],run_id=entry['run_id'],user=reason_class(rules,code)=='user_required')
            finding['last_seen']=entry['last_seen']
            found.append(finding)
    dedup={f['fingerprint']:f for f in found}
    return dict(started_at=at,status='completed',platforms=rows,problems=list(dedup.values()),
        incidents=ledger,
        daily=dict(status=token(daily.get('status')),last_progress_at=progress or None,
                   current_step=token(daily.get('current_step')),reason_code=token(daily.get('reason_code')),
                   next_resume_at=epoch(daily.get('next_resume_at'))),
        heartbeat_last=last,monitor={p:dict(count=r.get('count',0),reason_code=token(r.get('reason_code')))
            for p,r in monitor.get('platforms',{}).items()},disk_free_mb=free_mb,
        deployment_health=health,alerts=alerts,alert_watermark=max_alert,
        unsent_notifications=store.connection.execute("SELECT COUNT(*) FROM notifications WHERE status<>'sent'").fetchone()[0],
        database_check=store.connection.execute('PRAGMA quick_check').fetchone()[0])


def read_receipt(value):
    try:
        data=json.loads(value)
        return data if isinstance(data,dict) else {}
    except (ValueError,TypeError): return {}


def render(report):
    rows=[]
    for r in report['platforms']:
        rows.append((PLATFORM_LABELS[r['platform']],str(r['sent']),str(r['unknown']),str(r['failed']),
                     str(r['attempts']) if r['enabled'] else '已停用：'+r['disabled_reason']))
    lines=['每日自检',*table(['平台','成功','不明','失败','尝试/状态'],rows,numeric=(1,2,3)),
        f"daily={report['daily']['status']} 步骤={report['daily']['current_step']} 原因={report['daily']['reason_code']} 最后进展={report['daily']['last_progress_at']} 下次={report['daily']['next_resume_at']}",
        f"心跳={report['heartbeat_last']} 磁盘余量={report['disk_free_mb']}MB 部署={report['deployment_health']}",
        '新告警='+str(len(report['alerts']))+' 未送达通知='+str(report['unsent_notifications'])+' 数据库='+report['database_check'],
        *[f"monitor {p}: 连续失败={v['count']} 原因={v['reason_code']}" for p,v in report['monitor'].items()],
        *[f"{f['platform']} {f['reason_code']} ×{f['count']}" for f in report['problems']]]
    if 'funnel' in report:
        f=report['funnel']; rate=f['seven_day_reply_rate']
        lines+=['求职漏斗',*table(['投递','新回复（分类）','待回复','面试邀约','近7天回复率'],[
            (str(f['applied']),json.dumps(f['replies'],ensure_ascii=False),str(f['pending']),str(f['interviews']),
             f'{rate:.1%}' if rate is not None else '无投递')])]
    if 'funnel' in report:
        counts=report.get('incident_counts',{})
        lines.append(f"待处理问题：Codex 深度 {counts.get('codex-deep',0)} 个 / 你 {counts.get('user',0)} 个")
    return '\n'.join(lines)
