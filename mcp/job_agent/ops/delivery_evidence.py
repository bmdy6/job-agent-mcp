"""Read-only proof for retiring never-started, audit-only delivery diagnostics."""
from datetime import datetime, time
from zoneinfo import ZoneInfo
from job_agent.ops.check import collect, epoch, excluded_delivery_diagnostic, problem
from job_agent.platforms.spec import PLATFORM_LABELS


def eligible(store, config, home, data, at):
    """Fail closed on incomplete/mixed evidence, workers or any prior repair effects.

    Reconstruct each stored cumulative day at its actual observation cutoff.
    Retained rows must positively account for every contribution; a quiet current
    window alone proves nothing. This function performs no writes or remote calls.
    """
    candidates=[]
    deliveries=store.list_deliveries()
    jobs={j['id']:j for j in store.list_jobs(include_deleted=True)}
    zone=ZoneInfo(config.engine.timezone)
    current=None
    reports={}
    for fp,item in data.get('items',{}).items():
        f=item.get('finding',{})
        p,code=f.get('platform'),f.get('reason_code')
        if (item.get('phase')!='queued' or f.get('stage','diagnostic')!='diagnostic'
                or p not in PLATFORM_LABELS or code not in {'still_unknown','sent_confirmed','not_sent','risk_control'}
                or f.get('location')!=f'mcp/job_agent/platforms/{p}/apply.py'
                or fp!=problem(p,code,f['location'])['fingerprint'] or f.get('fingerprint')!=fp):
            continue
        if any(item.get(k) for k in (
                'attempts','deep_attempts','failed_repairs','deep_failures','task','pid','started_at',
                'worker_owner','uncertain_workers','pr','pr_identity','pr_repository','head','merge_sha',
                'mutation_intent','confirmed_merge',
                'deployed_at','released_sha','disposition','restore_pending','suspension_pending',
                'breaker_recovery','reopen_issue')):
            continue
        if any(h.get('status') in {'fixing','pr_open','deployed','verifying','resolved'} for h in item.get('history',[])):
            continue
        sources=item.get('sources',{}); times=item.get('source_times',{})
        if (not sources or set(sources)!=set(times)
                or any(type(n) is not int or n<1 for n in sources.values())
                or any(type(t) not in (int,float) or not 0<t<=at for t in times.values())
                or sum(sources.values())!=item.get('count') or f.get('count')!=item.get('count')):
            continue
        matching=[d for d in deliveries if jobs.get(d['job_id'],{}).get('platform')==p
                  and d['reason_code']==code]
        # A real same-code historical risk or unsupported delivery kind is a veto,
        # even if it predates the persisted day or was superseded later.
        if not matching or any(not excluded_delivery_diagnostic(d) or epoch(d['created_at']) is None
                               for d in matching):
            continue
        if current is None:
            current={v['fingerprint'] for v in collect(store,config,home,at,since=0,free_mb=9999)['incidents']}
        if fp in current: continue  # Includes retained log/notification/worker evidence.
        proven=True
        for day,n in sources.items():
            cutoff=epoch(times[day])
            try:
                date=datetime.strptime(day,'%Y-%m-%d').date()
                start=datetime.combine(date,time.min,zone).timestamp()
            except (ValueError,TypeError):
                proven=False; break
            if (cutoff is None or cutoff>at or datetime.fromtimestamp(cutoff,zone).date()!=date):
                proven=False; break
            stamps=[epoch(d['created_at']) for d in matching if start<=epoch(d['created_at'])<=cutoff]
            if len(stamps)!=n or max(stamps,default=None)!=cutoff:
                proven=False; break
            key=(day,cutoff)
            if key not in reports:
                reports[key]={v['fingerprint']:v for v in collect(store,config,home,cutoff,
                    since=start,free_mb=9999,_legacy_delivery_evidence=True)['incidents']}
            historical=reports[key].get(fp,{})
            if historical.get('count')!=n or historical.get('last_seen')!=cutoff:
                proven=False; break
        if (proven and item.get('last_seen')==max(times.values())
                and item.get('first_seen')==min(times.values())):
            candidates.append(fp)
    return candidates
