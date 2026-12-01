"""Incident projection and privacy-safe journal. GitHub remains the issue authority."""
from datetime import datetime, timezone
import hashlib
import json
import re

from job_agent.ops.check import problem, token
from job_agent.config.ops import reason_class
from job_agent.store.incident_events import export

OWNERS = ('auto-ops', 'codex-deep', 'user')
TERMINAL = {'resolved', 'ignored'}
PHASES = {'queued':'assigned', 'starting':'fixing', 'fixing':'fixing',
          'awaiting_pr':'pr_open', 'merging':'pr_open', 'merged':'pr_open',
          'awaiting_deploy':'pr_open', 'deploying':'pr_open', 'deployed':'deployed', 'verifying':'verifying', 'resolved':'resolved'}


def safe_run_id(value):
    value=token(value,'')
    if not value: return ''
    if re.fullmatch(r'(?:[a-z_]+:)?[a-f0-9-]{32,36}|run:[a-f0-9]{24}',value): return value
    return 'run:'+hashlib.sha256(value.encode()).hexdigest()[:24]


def safe_code(value):
    value=token(value)
    exceptions={'RuntimeError','ValueError','TimeoutError','KeyboardInterrupt','SystemExit'}
    secret=re.search(r'(?:gh[pousr]_|github_pat_|AKIA|\d{11})',value)
    if not secret and (re.fullmatch(r'[a-z][a-z0-9_]*(?::[A-Za-z0-9_]+)?',value) or value in exceptions):
        return value
    return 'unknown_'+hashlib.sha256(value.encode()).hexdigest()[:16]


def safe_finding(f):
    from job_agent.platforms.spec import PLATFORM_LABELS
    platform=f.get('platform','all')
    if platform not in {*PLATFORM_LABELS,'all','unknown'}: platform='unknown'
    out=problem(platform,safe_code(f.get('reason_code','unknown')),f.get('location',''),
                max(1,int(f.get('count',1))),run_id=safe_run_id(f.get('run_id')),user=f.get('user_required') is True)
    stage=token(f.get('stage'),'diagnostic')
    out['stage']=stage
    if stage!='diagnostic':
        out['fingerprint']=hashlib.sha256(('ops\x1f'+stage+'\x1f'+out['reason_code']).encode()).hexdigest()[:24]
    return out


def status(item):
    if item.get('phase')=='resolved': return 'resolved'
    if item.get('owner')=='user': return 'needs_user'
    if item.get('phase')=='ignored': return 'ignored'
    if item.get('owner')=='codex-deep' and item.get('phase') in ('queued','held','halted','held_running','issue_pending'):
        return 'needs_deep'
    return PHASES.get(item.get('phase'),'new')


def rows(data, owner=None, opened=False):
    result=[]
    for fp,item in data.get('items',{}).items():
        if 'finding' not in item: continue
        row=dict(safe_finding(item['finding']),fingerprint=fp,owner=item.get('owner','auto-ops'),
                 status=status(item),count=item.get('count',item['finding'].get('count',1)),
                 first_seen=item.get('first_seen',item.get('created_at')),last_seen=item.get('last_seen'),
                 issue=item.get('issue'),issue_repository=item.get('issue_repository'),
                 issue_binding_error=item.get('issue_binding_error'),pr=item.get('pr'))
        if owner and row['owner']!=owner or opened and row['status'] in TERMINAL: continue
        result.append(row)
    return sorted(result,key=lambda r:(r['owner'],r['fingerprint']))


def intake(data, finding, rules, at, source, *, cumulative=False):
    f=safe_finding(finding); fp=f['fingerprint']
    item=data['items'].get(fp)
    kind=reason_class(rules,f['reason_code'])
    if item is None:
        owner=('user' if f['user_required'] or kind=='user_required' else
               'codex-deep' if f['stage']!='diagnostic' or kind=='unknown' else 'auto-ops')
        item=dict(finding=f,owner=owner,phase='ignored' if kind=='expected' else 'queued',
                  failed_repairs=0,attempts=0,created_at=at,first_seen=finding.get('first_seen',finding.get('last_seen',at)),last_seen=finding.get('last_seen',at),count=0,
                  run_id=f['run_id'],history=[],sources={})
        data['items'][fp]=item
    previous=item.setdefault('sources',{}).get(source,0)
    source_times=item.setdefault('source_times',{})
    observed=finding.get('last_seen',at)
    amount=max(0,f['count']-previous) if cumulative else (0 if previous else f['count'])
    if cumulative and not amount and observed>source_times.get(source,0): amount=1
    if amount:
        item['sources'][source]=max(previous,f['count'])
        source_times[source]=observed
        item['count']=item.get('count',0)+amount
        item['last_seen']=max(item.get('last_seen',at),finding.get('last_seen',at))
        item['finding']['count']=item['count']
        if f['run_id']: item['run_id']=f['run_id']
    # Keep source receipts alongside full history so old reports remain idempotent.
    return item,amount


def sync(store,data,at):
    """Record every owner/status/link/count transition with allowlisted evidence only."""
    changed=False
    for fp,item in data.get('items',{}).items():
        if 'finding' not in item: continue
        item.setdefault('owner','auto-ops')
        projection=dict(owner=item['owner'],status=status(item),count=item.get('count',item['finding'].get('count',1)),
                        issue=item.get('issue'),issue_repository=item.get('issue_repository'),
                        issue_binding_error=item.get('issue_binding_error'),pr=item.get('pr'),failed_repairs=item.get('failed_repairs',0),
                        deep_failures=item.get('deep_failures',0),last_failure=token(item.get('last_failure'),''))
        item['status']=projection['status']
        if projection==item.get('_journal'): continue
        f=safe_finding(item['finding'])
        event=dict(time=datetime.fromtimestamp(at,timezone.utc).isoformat(),fingerprint=fp,
                   reason_code=f['reason_code'],platform=f['platform'],stage=f['stage'],
                   run_id=safe_run_id(item.get('run_id')),location=f['location'],
                   summary=f['reason_code'],**projection)
        changed=True
        item.setdefault('history',[]).append(event)
        store.append_event(event,source_key='incident:'+fp+':'+str(len(item['history'])))
        item['_journal']=projection
    return changed
