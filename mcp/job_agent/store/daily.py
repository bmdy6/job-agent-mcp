"""Daily queue policy and frozen delivery identities; no browser/network work here."""
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from job_agent.domain.fit import screen
from job_agent.engine.cooldown import (duplicate, company_duplicate, same_company, normalize,
                                      CONFIRMED_APPLICATION_REASONS, CooldownSettings)
from job_agent.config.calendar import effective_limit


class DailyQueue:
    def tailor_bound_ids(self):
        return {row[0] for row in self.connection.execute("""SELECT DISTINCT json_extract(item.value, '$.job_id')
            FROM batches, json_each(batches.greetings_json, '$._tailor') AS item
            WHERE item.value IS NOT NULL""")}

    def tailor_bound(self, job_id):
        return job_id in self.tailor_bound_ids()

    def precheck_retry_exhausted(self, job_id):
        """Two persisted pre-effect failures exhaust the single automatic retry."""
        return self.connection.execute("""SELECT COUNT(*)>=2 FROM deliveries
            WHERE job_id=? AND status='failed' AND reason_code='precheck_error'""",
            (job_id,)).fetchone()[0] == 1

    def freshness_retry_exhausted(self, job_id):
        """An unreadable stale vacancy gets one automatic retry, without sending."""
        return self.connection.execute("""SELECT COUNT(*)>=2 FROM deliveries
            WHERE job_id=? AND status='pending' AND reason_code='freshness_unknown'""",
            (job_id,)).fetchone()[0] == 1

    def attempt_times(self, platform):
        return [r[0] for r in self.connection.execute("""SELECT a.attempted_at FROM delivery_attempts a
            JOIN jobs j ON j.id=a.job_id WHERE j.platform=?""",(platform,))]

    def not_started_proven(self, job_id):
        """Only adapter-proven no-effect evidence resolves its own pre-effect marker.

        A real unknown receipt (including one from another batch) always wins.
        """
        latest=self.connection.execute('SELECT * FROM deliveries WHERE job_id=? ORDER BY id DESC LIMIT 1',(job_id,)).fetchone()
        if not latest or latest['status']!='skipped' or latest['reason_code'] not in {'not_started','agency_identity_unverified'}:
            return False
        return not self.connection.execute("""SELECT 1 FROM deliveries u WHERE job_id=? AND
            (status='sent' OR (status='unverified' AND
                (reason_code<>'interrupted' OR batch_id IS NULL OR NOT EXISTS (
                    SELECT 1 FROM deliveries n WHERE n.job_id=u.job_id AND n.batch_id=u.batch_id
                    AND n.id>u.id AND n.status='skipped' AND n.reason_code IN ('not_started','agency_identity_unverified'))))) LIMIT 1""",
            (job_id,)).fetchone()

    def uncertain_events(self):
        events=[dict(r) for r in self.connection.execute("""SELECT u.job_id,
            MAX(CAST(strftime('%s',u.created_at) AS REAL)) AS attempted_at
            FROM deliveries u WHERE u.status='unverified' GROUP BY u.job_id
            HAVING MAX(u.id)>COALESCE((SELECT MAX(s.id) FROM deliveries s
                WHERE s.job_id=u.job_id AND (s.status='sent' OR s.kind='readonly_retry')),0)""")]
        return [r for r in events if not self.not_started_proven(r['job_id'])]

    def identity(self, job):
        row = self.connection.execute('SELECT * FROM jobs WHERE platform=? AND platform_job_id=?',
                                      (job.platform,job.job_id)).fetchone()
        return dict(row) if row else {}

    def _cooldown_history(self, settings, at):
        # Frozen identities survive collection edits. Legacy confirmed applications
        # may lack an identity row or queue snapshot: fall back to their saved job.
        cutoff = at - max(settings.days, settings.company_days) * 86400
        return self.connection.execute('''SELECT
            d.job_id, COALESCE(i.platform,j.platform) AS platform,
            COALESCE(i.company,j.company) AS company, COALESCE(i.title,j.title) AS title,
            COALESCE(i.hr_name,j.hr_name) AS hr_name, COALESCE(i.hr_id,j.hr_id) AS hr_id,
            COALESCE(i.attempted_at,CAST(strftime('%s',d.created_at) AS REAL)) AS attempted_at
            FROM deliveries d JOIN jobs j ON j.id=d.job_id
            LEFT JOIN delivery_identities i ON i.delivery_id=d.id
            WHERE (d.status='sent' OR d.reason_code IN (?,?))
            AND COALESCE(i.attempted_at,CAST(strftime('%s',d.created_at) AS REAL))>?
            UNION ALL
            SELECT job_id, json_extract(detail,'$.platform'), json_extract(detail,'$.company'),
                   json_extract(detail,'$.title'), '', '', CAST(strftime('%s',occurred_at) AS REAL)
            FROM source_history WHERE source_key GLOB 'manual_application:decision:*'
                AND action='job_agent_application_event' AND CAST(strftime('%s',occurred_at) AS REAL)>?''',
            (*CONFIRMED_APPLICATION_REASONS, cutoff, cutoff))

    def duplicate_for(self, job, settings=None, clock=None, *, company_only=False):
        settings = settings or CooldownSettings.model_validate((self._run_config or {}).get('cooldown', {}))
        at = time.time() if clock is None else clock
        target = self.identity(job)
        matches = company_duplicate if company_only else duplicate
        for row in self._cooldown_history(settings, at):
            if matches(target,dict(row),settings,at):
                return True
        # A terminal uncertain queue entry is never retried and conservatively reserves its identity.
        for row in self.connection.execute("""SELECT j.*,COALESCE(q.attempted_at,?) AS attempted_at FROM jobs j
            JOIN delivery_queue q ON j.id=q.job_id WHERE q.status='unverified'""", (at,)):
            if matches(target,dict(row),settings,at):
                return True
        for event in self.uncertain_events():
            prior=self.get_job(event['job_id'])
            if prior and matches(target,{**prior,'attempted_at':event['attempted_at'] or at},settings,at):
                return True
        if settings.block_replied_company_days > 0:
            for row in self.connection.execute('''SELECT DISTINCT j.company FROM replies r
                JOIN jobs j ON j.id=r.job_id WHERE r.direction IN ('inbound','outbound')
                AND TRIM(r.body)<>'' AND CAST(strftime('%s',r.occurred_at) AS REAL)>?''',
                (at-settings.block_replied_company_days*86400,)):
                if same_company(target,dict(row),settings):
                    return True
        return False

    def daily_candidates(self, settings, *, cutoff, clock=None, max_per_platform=None, blocked=(),
                         planning_exclusions=None, candidate_counts=None, tiering=None, tailor_candidates=None, manual_candidates=None):
        from job_agent.engine.models import Job
        at = time.time() if clock is None else clock
        day = datetime.fromtimestamp(at,ZoneInfo(settings.timezone)).date()
        blocked=set(blocked)|self.paused_platforms().keys()
        remaining = {}
        for p, cfg in settings.platforms.items():
            used = sum(datetime.fromtimestamp(ts,ZoneInfo(settings.timezone)).date()==day
                       for ts in self.attempt_times(p))
            limit = effective_limit(settings, p, at)
            remaining[p] = None if limit is None else max(0,limit-used)
            if max_per_platform is not None:
                remaining[p] = max_per_platform if remaining[p] is None else min(remaining[p], max_per_platform)
        sent_today={r['job_id'] for r in self.connection.execute(
            "SELECT job_id,created_at FROM deliveries WHERE status='sent'")
            if datetime.fromisoformat(r['created_at'].replace('Z','+00:00')).astimezone(ZoneInfo(settings.timezone)).date()==day}
        uncertain={r['job_id'] for r in self.uncertain_events()}
        reconciled={r[0] for r in self.connection.execute("SELECT DISTINCT job_id FROM deliveries WHERE kind='reconcile'")}
        recent_applications={r['job_id'] for r in self._cooldown_history(settings.cooldown, at)}
        def exclude(platform, reason):
            if planning_exclusions is not None:
                counts=planning_exclusions.setdefault(platform,{})
                counts[reason]=counts.get(reason,0)+1

        from job_agent.store.manual import owned_ids
        manual = owned_ids(self)
        bound = self.tailor_bound_ids()
        eligible=[]
        for row in self.connection.execute('''SELECT j.*,q.status AS queue_status,q.reason_code,q.attempted_at,q.error_detail AS queue_error_detail
                FROM jobs j LEFT JOIN delivery_queue q ON j.id=q.job_id
                WHERE j.deleted_at IS NULL AND j.url<>'' AND NOT EXISTS (
                    SELECT 1 FROM source_history h WHERE h.job_id=j.id AND h.action='monitor_inbound_job') '''):
            j=dict(row); p=j['platform']; status=j['queue_status']
            if j['id'] in manual:
                exclude(p, 'manual_application')
                continue
            if j['id'] in bound:
                exclude(p, 'tailor_human_review')
                continue
            if j['id'] in reconciled:
                continue  # An audit outcome never authorizes another application.
            if p not in settings.platforms or not settings.platforms[p].enabled:
                continue
            if reason := screen(j, settings):
                exclude(p, reason)
                continue
            from job_agent.runtime_policy import describe
            if status and not describe(j['reason_code']).known:
                exclude(p, 'unknown_reason')
                continue
            if status=='skipped' and j['reason_code']=='agency_identity_unverified':
                from job_agent.platforms.boss.identity import agency_quarantined
                if agency_quarantined(j,j['queue_error_detail']):
                    exclude(p,'agency_identity_unverified')
                    continue
            if j['id'] in sent_today:
                continue
            if j['id'] in uncertain or status=='unverified' or (status=='skipped' and j['reason_code'] not in {'cooldown','legacy_filtered','duplicate_company','company_duplicate','not_started','agency_identity_unverified'}):
                continue
            if status=='skipped' and j['reason_code'] in {'not_started','agency_identity_unverified'} and not self.not_started_proven(j['id']):
                continue
            # Match the confirmed-batch rebind rule; an attempted pending/failed
            # snapshot is not a fresh job, even if its latest status is stale.
            if status in {'pending','failed'} and j['attempted_at'] is not None:
                exclude(p,'attempted_pending')
                continue
            if status=='failed' and j['reason_code']=='precheck_error' and self.precheck_retry_exhausted(j['id']):
                exclude(p,'precheck_retry_exhausted')
                continue
            if status=='pending' and j['reason_code']=='freshness_unknown' and self.freshness_retry_exhausted(j['id']):
                exclude(p,'freshness_retry_exhausted')
                continue
            job=Job(p,j['platform_job_id'],j['url'])
            # Company scope does not require HR enrichment. The legacy role/HR
            # policy still defers unknown recruiter identities to the final check.
            known_identity=(status in {'sent','skipped'} or j['id'] in recent_applications
                            or bool(j['hr_name'] or j['hr_id']))
            if known_identity and self.duplicate_for(job,settings.cooldown,at):
                exclude(p,'known_cooldown')
                continue
            if not known_identity and self.duplicate_for(job,settings.cooldown,at,company_only=True):
                exclude(p,'company_cooldown')
                continue
            eligible.append(j)
        old=[j for j in eligible if j['id']<=cutoff]
        new=[j for j in eligible if j['id']>cutoff]
        # Keep the old/new cutoff; within each cohort city precedes activity, experience and score.
        from job_agent.store.scoring import scores
        native=scores(self)
        from job_agent.engine.job_ranking import rank_jobs
        from job_agent.engine.job_ranking import eligible_activity
        old=[j for j in old if eligible_activity(j,settings)]
        new=[j for j in new if eligible_activity(j,settings)]
        if tiering is not None and tiering.manual_application.enabled:
            from job_agent.engine.tiering import evaluate, manual_match

            def automatic(group):
                for job in group:
                    tier = evaluate(job, tiering, base_score=native.get(job['id'], {}).get('score'))
                    if not manual_match(job, tiering, tier['tier_score']):
                        job.update(tier)
                        yield job
                        continue
                    exclude(job['platform'], 'manual_application')
                    if manual_candidates is not None:
                        manual_candidates.append(dict(job, **tier))

            old, new = list(automatic(old)), list(automatic(new))
        if candidate_counts is not None:
            from collections import Counter
            candidate_counts.update(Counter(j["platform"] for j in old+new))
        if tiering is not None and tiering.enabled:
            from job_agent.engine.tiering import evaluate
            def tier_group(group):
                ordinary = []
                for job in group:
                    if 'tier_score' not in job:
                        job.update(evaluate(job, tiering, base_score=native.get(job['id'], {}).get('score')))
                    if job['tier'] == 'S':
                        if len((job.get('jd') or '').strip()) < 40:
                            exclude(job['platform'], 'missing_jd')
                            continue
                        exclude(job['platform'], 'tailor_human_review')
                        if tailor_candidates is not None and job['platform'] not in blocked:
                            tailor_candidates.append(job)
                    else:
                        ordinary.append(job)
                from job_agent.domain.fit import city_root
                priority = {city_root(city) for city in settings.city_priority} if tiering.manual_application.enabled else set()
                return sorted(ordinary, key=lambda job: (city_root(job['city']) not in priority,
                                                          -job['tier_score'], job['id']))
            groups = (tier_group(old), tier_group(new))
            old, new = groups
        else:
            groups = (rank_jobs(old,settings,native),rank_jobs(new,settings,native))
        chosen=[]
        chosen_companies=set()
        company_key=lambda j: normalize(j['company'],settings.cooldown.company_patterns)
        for group in groups:
            for j in group:
                if j['platform'] not in blocked and (remaining[j['platform']] is None or remaining[j['platform']]>0):
                    company=company_key(j) if settings.cooldown.company_days>0 else ''
                    if company and company in chosen_companies:
                        exclude(j['platform'],'company_cooldown')
                        continue
                    chosen.append(j)
                    if company:
                        chosen_companies.add(company)
                    if remaining[j['platform']] is not None:
                        remaining[j['platform']]-=1
            if any(j not in chosen and j['platform'] not in blocked
                   and (settings.cooldown.company_days==0 or not company_key(j)
                        or company_key(j) not in chosen_companies)
                   and (remaining[j['platform']] is None or remaining[j['platform']]>0) for j in old):
                break
        return chosen

    def daily_rebindable(self, row, job, config):
        from job_agent.runtime_policy import describe
        from job_agent.store.manual import owned
        if owned(self, self.identity(job)['id']) or self.tailor_bound(self.identity(job)['id']):
            return False
        if row and not describe(row['reason_code']).known:
            return False
        if self.connection.execute("SELECT 1 FROM deliveries WHERE job_id=? AND kind='reconcile' LIMIT 1", (self.identity(job)['id'],)).fetchone():
            return False
        if self.identity(job)['id'] in {r['job_id'] for r in self.uncertain_events()}:
            return False
        if not row:
            return True
        if row['status']=='pending' and row['reason_code']=='freshness_unknown' and self.freshness_retry_exhausted(self.identity(job)['id']):
            return False
        if row['status']=='failed' and row['reason_code']=='precheck_error' and self.precheck_retry_exhausted(self.identity(job)['id']):
            return False
        if row['status']=='skipped' and row['reason_code']=='agency_identity_unverified':
            from job_agent.platforms.boss.identity import agency_quarantined
            if agency_quarantined(self.identity(job),row['error_detail']):
                return False
        if row['status'] in {'unverified'}:
            return False
        if row['status']=='skipped' and row['reason_code'] not in {'cooldown','legacy_filtered','duplicate_company','company_duplicate','not_started','agency_identity_unverified'}:
            return False
        if row['status']=='skipped' and row['reason_code'] in {'not_started','agency_identity_unverified'}:
            return self.not_started_proven(self.identity(job)['id'])
        if row['status'] in {'sent','skipped'}:
            return not self.duplicate_for(job,CooldownSettings.model_validate(config.get('cooldown',{})))
        return row['status'] in {'pending','failed'} and row['attempted_at'] is None
