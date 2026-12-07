"""Only public Store methods; no SQL and no schema migration."""
from datetime import datetime, timezone

def jobs_by_id(store):
    return {j['id']: j for j in store.list_jobs(include_deleted=True)}

def sent_jobs(store):
    """Compatibility name: listenable jobs, not a delivery-success statistic."""
    return {j['id']: j for j in store.list_monitor_jobs()}

def ingest(store, platform, events, *, cursor=None):
    with store.transaction():
        all_jobs = jobs_by_id(store)
        eligible = {(j['platform'], str(j['platform_job_id'])): j for j in sent_jobs(store).values()}
        seen = {(all_jobs[r['job_id']]['platform'], r['message_id']) for r in store.list_replies()}
        # Resolve inbound identities before outbound history, regardless of API order.
        for event in events:
            identity = (event.platform, event.platform_job_id)
            if (event.platform == platform and event.direction == 'incoming' and event.message_id
                    and event.platform_job_id and event.extra.get('recruitment') is True
                    and identity not in eligible and (event.platform, event.message_id) not in seen):
                eligible[identity] = store.track_inbound_job(platform=platform,
                    platform_job_id=event.platform_job_id, company=event.company, title=event.job_title)
        added = 0
        for event in events:
            direction = {'incoming':'inbound','outgoing':'outbound'}.get(event.direction)
            key = (event.platform, event.message_id)
            job = eligible.get((event.platform, event.platform_job_id))
            if (event.platform != platform or direction is None or not event.message_id
                    or not job or key in seen):
                continue
            store.add_reply(job['id'], message_id=event.message_id, direction=direction, body=event.body,
                            occurred_at=datetime.fromtimestamp(event.occurred_at, timezone.utc).isoformat(), chat_url=event.chat_url,
                            id_origin='application_status' if event.platform == '51job' and event.extra.get('id_origin') == 'application_status' else 'platform')
            seen.add(key)
            added += 1
        if cursor is not None:
            if platform == 'zhilian':
                for summary in cursor.pending.values():
                    if not summary.last_message_id.startswith('summary:') or summary.last_time is None:
                        continue
                    latest = next((e for e in events if e.platform == platform
                        and e.direction in {'incoming','outgoing'} and (platform, e.message_id) in seen
                        and e.message_id.startswith(summary.conversation_id+':')
                        and e.occurred_at >= summary.last_time), None)
                    if latest:
                        store.bind_monitor_summary(platform, summary, latest.message_id)
            cursor.commit(store)
        return added
