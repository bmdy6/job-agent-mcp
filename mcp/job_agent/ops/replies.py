"""User-only pending reply reminders and unique-job funnel; never sends to HR."""
import json
from job_agent.service.reply_classification import rule
from job_agent.service.draft_reply import suggest
from job_agent.textfmt import table, clip

INTENT = {'question','resume_request','interview'}


def effective_category(row):
    # Screening criteria can mention rejection; explicit questionnaire rules win.
    found = rule(row['body'])
    return (found or {}).get('category') or row['classification']


def pending(store, config, *, include_draft=True):
    jobs = {j['id']:j for j in store.list_jobs()}
    inbound, latest_out = {}, {}
    from job_agent.ops.check import epoch
    for row in store.list_replies():
        if row['id_origin'] != 'platform' or row['is_excerpt'] or row['job_id'] not in jobs:
            continue
        stamp = epoch(row['occurred_at'])
        if stamp is None:
            continue
        if row['direction']=='inbound':
            inbound.setdefault(row['job_id'],[]).append((stamp,row))
        elif row['direction']=='outbound':
            latest_out[row['job_id']]=max(latest_out.get(row['job_id'],float('-inf')),stamp)
    result = []
    for jid,messages in sorted(inbound.items()):
        candidates=[]
        for stamp,row in sorted(messages,key=lambda pair:(pair[0],pair[1]['id'])):
            if stamp<=latest_out.get(jid,float('-inf')):
                continue
            category = effective_category(row)
            if category=='rejection':
                candidates=[]
            elif category in INTENT:
                candidates.append((row,category))
        if not candidates:
            continue
        row,category=candidates[-1]
        row={**row,'body':'\n'.join(r['body'] for r,c in candidates)[-6000:]}
        draft = suggest(store,row,config,job=jobs[jid],category=category,use_model=False) if include_draft else None
        result.append(dict(reply_id=row['id'],job_id=jid,company=jobs[jid]['company'],
            title=jobs[jid]['title'],question=row['body'],category=category,
            draft=((draft or {}).get('text') or '请根据真实情况回答；简历请本人确认后发送。') if include_draft else '',
            chat_url=row.get('chat_url') or '',platform=jobs[jid]['platform']))
    return result


def render(rows, *, anonymize=False):
    # This private TG view deliberately contains questions/links. Never put it in public issues/logs.
    values=[]
    for i,row in enumerate(rows,1):
        if anonymize:
            questions={'question':'筛选问题（已脱敏）','resume_request':'索要简历','interview':'面试邀约（已脱敏）'}
            values.append((f'公司{i}', 'AI应用开发（脱敏）', questions.get(row['category'],'待回复'),
                           '按 qa.yaml 真实答案回复（未发送）','[私有聊天链接]'))
        else:
            values.append((clip(row['company'],20),clip(row['title'],24),clip(row['question'],70),
                           clip(row['draft'],100),row['chat_url'] or '链接未提供'))
    return '\n'.join(['待你回复（系统不会代发）',*table(['公司','岗位','HR 问了什么','建议回复','聊天链接'],values)])


def funnel(store, config, at):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from job_agent.ops.check import epoch
    zone=ZoneInfo(config.engine.timezone)
    day=datetime.fromtimestamp(at,zone).date()
    start=datetime.combine(day-timedelta(days=6),datetime.min.time(),zone).timestamp()
    jobs={j['id'] for j in store.list_jobs()}
    first={}
    for d in store.list_deliveries():
        stamp=epoch(d['created_at'])
        if d['status']=='sent' and stamp is not None and d['job_id'] in jobs:
            first[d['job_id']]=min(first.get(d['job_id'],float('inf')),stamp)
    today={j for j,t in first.items() if datetime.fromtimestamp(t,zone).date()==day}
    cohort={j for j,t in first.items() if start<=t<=at}
    replied=set(); categories={}; invitations=set()
    for r in store.list_replies():
        stamp=epoch(r['occurred_at'])
        if (r['direction']!='inbound' or r['id_origin']!='platform' or r['is_excerpt']
                or stamp is None or stamp>at or r['job_id'] not in jobs):
            continue
        category=effective_category(r) or 'other'
        if r['job_id'] in cohort and stamp>=first[r['job_id']]:
            replied.add(r['job_id'])
        if datetime.fromtimestamp(stamp,zone).date()==day:
            categories.setdefault(category,set()).add(r['job_id'])
            if category=='interview': invitations.add(r['job_id'])
    return dict(applied=len(today),replies={k:len(v) for k,v in sorted(categories.items())},
        pending=len(pending(store,config)),interviews=len(invitations),
        seven_day_applied=len(cohort),seven_day_replied=len(replied),
        seven_day_reply_rate=len(replied)/len(cohort) if cohort else None)
