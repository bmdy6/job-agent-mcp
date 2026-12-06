"""Read-only reporting queries; opening historical context never initializes a store."""
from contextlib import closing
from datetime import datetime, timedelta
import sqlite3
from job_agent.config import job_agent_home
from job_agent.engine.rate import operation_times


def success_counts(connection, now):
    start=now.replace(hour=0,minute=0,second=0,microsecond=0)
    end=start+timedelta(days=1)
    rows=connection.execute("""SELECT j.platform,COUNT(DISTINCT d.job_id) FROM deliveries d
        JOIN jobs j ON j.id=d.job_id WHERE d.status='sent' AND d.kind<>'followup'
        AND julianday(d.created_at)>=julianday(?) AND julianday(d.created_at)<julianday(?)
        GROUP BY j.platform ORDER BY j.platform""",(start.isoformat(),end.isoformat()))
    return {p:n for p,n in rows}


def hourly_times(connection, platforms, now):
    tables={r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE name IN ('operation_rate','delivery_attempts')")}
    has_rate='operation_rate' in tables
    return {p:operation_times([r[0] for r in connection.execute(
        "SELECT at FROM operation_rate WHERE platform=? AND scope='delivery' AND at>? AND at<=?",
        (p,now.timestamp()-3600,now.timestamp()))] if has_rate else [],
        [r[0] for r in connection.execute("""SELECT a.attempted_at FROM delivery_attempts a
        JOIN jobs j ON j.id=a.job_id WHERE j.platform=? AND a.attempted_at>? AND a.attempted_at<=?""",
        (p,now.timestamp()-3600,now.timestamp()))] if 'delivery_attempts' in tables else []) for p in platforms}


def legacy_context(report):
    """Enrich old JSON reports with facts from the matching day's read-only database."""
    try:
        when=datetime.fromisoformat(report.get('updated_at') or report.get('finished_at') or report.get('started_at','')).astimezone()
        path=job_agent_home()/'jobs.sqlite3'
        if not path.is_file():return {}
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as connection:
            return dict(today_success=success_counts(connection,when),
                        hourly_times=hourly_times(connection,report.get('delivery',{}),when),when=when)
    except (OSError,sqlite3.Error,ValueError,TypeError):
        return {}


def daily_trends(connection, config, *, cutoff=None):
    """Final outcome per job/local day; quota is reservations, never audit-row count."""
    from collections import Counter
    from zoneinfo import ZoneInfo
    from job_agent.config.calendar import effective_limit
    tz = ZoneInfo(config.engine.timezone)
    groups = {}
    def group(day, platform):
        return groups.setdefault((day,platform), dict(day=day,platform=platform,
            success=0,unverified=0,skipped=0,failed=0,quota_used=0,collection_pages_used=0,
            _reasons=Counter()))
    def day_of(stamp):
        if isinstance(stamp,(int,float)):
            return datetime.fromtimestamp(stamp,tz).date().isoformat()
        parsed=datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None:
            from datetime import timezone
            parsed=parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(tz).date().isoformat()
    latest = {}
    for row in connection.execute("""SELECT d.id,d.job_id,d.status,d.reason_code,d.created_at,j.platform
        FROM deliveries d JOIN jobs j ON j.id=d.job_id
        WHERE d.kind<>'legacy_snapshot' AND d.status IN ('sent','unverified','skipped','failed') ORDER BY d.id"""):
        day=day_of(row['created_at'])
        if cutoff and day<cutoff: continue
        latest[day,row['platform'],row['job_id']]=row
    for (day,platform,_),row in latest.items():
        item=group(day,platform)
        item[{'sent':'success'}.get(row['status'],row['status'])]+=1
        if row['reason_code']: item['_reasons'][row['reason_code']]+=1
    tables={r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    operations={}
    if 'operation_rate' in tables:
        for platform,at in connection.execute("SELECT platform,at FROM operation_rate WHERE scope='delivery'"):
            operations.setdefault(platform,[]).append(at)
    history={}
    if 'delivery_attempts' in tables:
        for platform,at in connection.execute('SELECT j.platform,a.attempted_at FROM delivery_attempts a JOIN jobs j ON j.id=a.job_id'):
            history.setdefault(platform,[]).append(at)
    for platform in operations.keys()|history.keys():
        for at in operation_times(operations.get(platform,[]),history.get(platform,[])):
            day=day_of(at)
            if not cutoff or day>=cutoff: group(day,platform)['quota_used']+=1
    if 'collection_usage' in tables:
        for platform,day,pages in connection.execute('SELECT platform,day,pages FROM collection_usage'):
            if not cutoff or day>=cutoff: group(day,platform)['collection_pages_used']=pages
    rows=[]
    for (day,platform),item in sorted(groups.items()):
        item['top_reasons']=[dict(reason=reason,count=n) for reason,n in sorted(item.pop('_reasons').items(),key=lambda pair:(-pair[1],pair[0]))[:3]]
        if platform in config.engine.platforms:
            at=datetime.fromisoformat(day+'T12:00:00').replace(tzinfo=tz).timestamp()
            limit=effective_limit(config.engine,platform,at)
            item.update(quota_limit=limit,quota_remaining=None if limit is None else max(0,limit-item['quota_used']))
        rows.append(item)
    return dict(timezone=config.engine.timezone,rows=rows,
        semantics='Final recorded outcome per job per local day, excluding legacy snapshots and pending markers; quota_used merges delivery reservations with earlier attempt history, including uncertain effects. Limits use current configuration; collection pages use collection_usage.day.')


def receipt_projection(connection, now, batch_ids=None):
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    # SQL identifies relevant jobs; only their projected audit history enters Python.
    predicate = "julianday(created_at)>=julianday(?) AND julianday(created_at)<julianday(?)"
    params = [start.isoformat(), end.isoformat()]
    if batch_ids:
        predicate += " OR batch_id IN (" + ",".join("?" for _ in batch_ids) + ")"
        params.extend(sorted(batch_ids))
    rows = connection.execute(f"""SELECT d.id,d.job_id,d.batch_id,d.kind,d.status,
        d.reason_code,d.created_at,d.error_detail,j.platform FROM deliveries d
        JOIN jobs j ON j.id=d.job_id WHERE d.kind IN ('attempt','reconcile')
        AND d.job_id IN (SELECT job_id FROM deliveries WHERE kind='attempt'
            AND ({predicate})) ORDER BY d.id""", params).fetchall()
    attempts = {}
    jobs = {r['job_id'] for r in rows}
    for job in jobs:
        for at, in connection.execute(
                'SELECT attempted_at FROM delivery_attempts WHERE job_id=?', (job,)):
            attempts.setdefault(job, []).append(at)
    return rows, attempts


def receipt_counts(connection, now, *, batch_ids=None, _projection=None):
    """Unique owned jobs by original attempt day, independent of quota and sent.

    Only native attempts establish a cohort. Reconciliation must link to that
    cohort; imported/manual/followup events cannot create or complete one.
    batch_ids optionally narrows the same read model to the current daily round.
    """
    import json
    from datetime import timezone
    from job_agent.platforms.spec import SPECS

    def instant(stamp):
        parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    rows, attempts = _projection if _projection is not None else receipt_projection(connection, now, batch_ids)
    groups, targets = {}, {}
    for raw in rows:
        row = dict(raw)
        if row['kind'] == 'attempt':
            key = (row['job_id'], row['batch_id'])
            group = groups.setdefault(key, dict(platform=row['platform'], rows=[], native=[]))
            group['native'].append(row)
        else:
            try:
                audit = json.loads(row['error_detail'])['reconciliation']
                key = targets.get(audit['latest_delivery_id'])
                if (key is None or audit['job_id'] != row['job_id'] or key[0] != row['job_id']
                        or audit['status'] != row['reason_code']):
                    continue
            except (ValueError, TypeError, KeyError):
                continue
            group = groups[key]
        group['rows'].append(row)
        targets[row['id']] = key

    cohorts = []
    partial_reasons = {'application_confirmed_greeting_unknown', 'application_confirmed_attachment_unknown'}
    for (job, batch), group in groups.items():
        platform = group['platform']
        spec = SPECS.get(platform)
        if spec is None:
            continue
        native = group['native']
        # The interrupted marker is persisted before dispatch. Earlier pending or
        # prefilter records are not an application attempt and must not set its day.
        effects = [r for r in native if r['status'] == 'sent' or (r['status'] == 'unverified' and
            r['reason_code'] in partial_reasons | {'interrupted', 'effect_error'})]
        if native[-1]['status'] == 'skipped' and native[-1]['reason_code'] in {'not_started','agency_identity_unverified'}:
            effects = []
        if not effects:
            continue
        try:
            start = instant(effects[0]['created_at'])
            end = instant(native[-1]['created_at'])
        except (ValueError, TypeError, AttributeError):
            continue
        reserved = [at for at in attempts.get(job, []) if start.timestamp()-1 <= at <= end.timestamp()+1]
        original = datetime.fromtimestamp(min(reserved), timezone.utc) if reserved else start
        fact = dict(application_confirmed=False, complete_receipts=False,
                    greeting_confirmed=False, attachment_confirmed=False)
        negative = False
        for row in group['rows']:
            native_sent = (row['kind'] == 'attempt' and row['status'] == 'sent'
                           and row['reason_code'] not in partial_reasons)
            code = None
            if row['kind'] == 'reconcile' and row['status'] == 'sent':
                try:
                    code = json.loads(row['error_detail'])['reconciliation']['evidence']['code']
                except (ValueError, TypeError, KeyError):
                    pass
            if row['kind'] == 'reconcile' and row['status'] == 'failed' and row['reason_code'] == 'not_sent':
                negative = True
            application = spec.action_id == 'apply_resume' and (
                (native_sent and spec.resume_flow_verified) or row['reason_code'] in partial_reasons or
                code in {'application_record','application_record_day'})
            fact['application_confirmed'] |= application
            greeting = (native_sent and (spec.action_id == 'greeting' or spec.supports_application_receipt)) or (
                code == 'outgoing_message' and spec.action_id == 'greeting') or (
                code == 'zhilian_outgoing_message' and spec.supports_application_receipt)
            fact['greeting_confirmed'] |= greeting
            fact['attachment_confirmed'] |= native_sent and spec.requires_attachment_for_resume
            fact['complete_receipts'] |= (native_sent and (spec.action_id == 'greeting' or spec.resume_flow_verified)) or (
                code == 'outgoing_message' and spec.action_id == 'greeting')
        # A greeting audit can complete a known application, never establish one.
        if spec.supports_application_receipt:
            fact['complete_receipts'] |= fact['application_confirmed'] and fact['greeting_confirmed']
        fact['_unknown'] = not negative and not fact['complete_receipts'] and not fact['application_confirmed']
        cohorts.append((platform, job, batch, original, fact))

    # A repeated native success cannot turn yesterday's confirmed job into a
    # new application today. Failed/negative attempts do not pin a future retry.
    confirmed_dates = {}
    for platform, job, _, original, fact in cohorts:
        if fact['application_confirmed'] or fact['greeting_confirmed']:
            key = (platform, job)
            confirmed_dates[key] = min(original, confirmed_dates.get(key, original))
    jobs = {}
    for platform, job, batch, original, fact in cohorts:
        if batch_ids is not None and batch not in batch_ids:
            continue
        first = confirmed_dates.get((platform, job), original)
        if (batch_ids is None and original.astimezone(now.tzinfo).date() != now.date()) or (
                original > first and first.astimezone(now.tzinfo).date() != now.date()):
            continue
        combined = jobs.setdefault((platform, job), dict.fromkeys(fact, False))
        for key, value in fact.items():
            combined[key] |= value

    result = {}
    for (platform, _), fact in jobs.items():
        item = result.setdefault(platform, dict(action_id=SPECS[platform].action_id,
            attempted=0, application_confirmed=0, complete_receipts=0,
            greeting_confirmed=0, attachment_confirmed=0, partial=0, uncertain=0))
        item['attempted'] += 1
        for key, value in fact.items():
            if not key.startswith('_'):
                item[key] += int(value)
        item['partial'] += int(fact['application_confirmed'] and not fact['complete_receipts'])
        item['uncertain'] += int(not fact['complete_receipts'] and not fact['application_confirmed'] and fact['_unknown'])
    return result
