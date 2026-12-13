"""Synchronous, resumable offline queue; no MCP or browser integration in P1 skeleton."""
from job_agent.observability import observed, report_error
import logging
from contextlib import ExitStack
from job_agent.browser.platform_lock import platform_lock, PlatformBusy
import random
import time
from datetime import datetime
from typing import Callable, Iterable
from zoneinfo import ZoneInfo
from job_agent.engine.adapters import FakeAdapter, PlatformAdapter
from job_agent.config.engine import EngineSettings
from job_agent.engine.models import Job, Record, Status, Reason
from job_agent.engine.resume_contract import resume_block_reason
from job_agent.config.calendar import delivery_policy, effective_limit
from job_agent.engine.preflight import FakePreflight, Preflight
from job_agent.engine.spaces import FakeTaskSpaces, TaskSpaces
from job_agent.engine.store import DeliveryStore
from job_agent.engine.rate import RateDeferred,RateLimiter
from job_agent.platforms.greeting import prepare_greeting, apply_hr_salutation
from job_agent.platforms.spec import spec_for


log = logging.getLogger(__name__)


class DeliveryEngine:
    def __init__(self, store: DeliveryStore, settings: EngineSettings,
                 adapters: dict[str, PlatformAdapter], preflight: Preflight, spaces: TaskSpaces,
                 *, clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep, safety=None, seed=None,
                 platform=None, task_space_name=None, old_cutoff=None):
        self.store, self.settings, self.adapters = store, settings, adapters
        self.preflight, self.spaces, self.clock, self.sleep = preflight, spaces, clock, sleep
        self.random=random.Random(seed)
        self._consecutive_failures={}
        self.platform_stops={}
        self._inactive_platforms=set()
        self.safety=safety
        self.platform, self.task_space_name = platform, task_space_name
        self.old_cutoff = old_cutoff

    def enqueue(self, jobs: Iterable[Job]) -> int:
        with self.store.exclusive():
            return sum(self.store.add(job) for job in jobs)

    @observed('delivery')
    def run(self, *, batch_token: str | None = None, should_stop: Callable[[], bool] = lambda: False) -> list[Record]:
        from job_agent.service.automation import allowed
        if not allowed('delivery'):
            return self.store.records()
        original_stop = should_stop
        should_stop = lambda: original_stop() or not allowed('delivery')
        cfg = EngineSettings.model_validate(self.settings.model_dump())
        space_name = self.task_space_name or cfg.task_space_name
        live = not cfg.dry_run
        if live:
            if not cfg.live_send_enabled or self.store.dry_run or not batch_token:
                raise NotImplementedError('Live delivery requires opt-in and a confirmed batch')
            from job_agent.platforms.registry import ADAPTERS
            from job_agent.platforms.preflight import AdapterPreflight
            if (type(self.preflight) is not AdapterPreflight or type(self.spaces) is not TaskSpaces
                    or any(type(a) is not ADAPTERS.get(p) for p, a in self.adapters.items())):
                raise ValueError('Live delivery requires registered concrete dependencies')
            if self.store.get_batch(batch_token)['status'] != 'confirmed':
                raise ValueError('Live delivery requires a confirmed batch')
        elif (not self.store.dry_run or type(self.preflight) is not FakePreflight
                or type(self.spaces) is not FakeTaskSpaces
                or any(type(a) is not FakeAdapter for a in self.adapters.values())):
            raise ValueError('Dry-run accepts only built-in offline fake dependencies')
        with self.store.exclusive():
            busy_platforms=set()
            busy_attempts={}
            greetings = {p: prepare_greeting(p, s.greeting, s.greeting_newline_separator,
                         paragraph_separator=s.greeting_paragraph_separator, greeting_mode=s.greeting_mode)
                         for p, s in cfg.platforms.items()}
            self.store.prepare_run(cfg.model_dump(),batch_token=batch_token,greetings=greetings)
            from job_agent.store.followup import batch_options
            self._followup = batch_options(self.store,batch_token) if hasattr(self.store,'get_batch') else None
            self._batch_token = batch_token
            self._run_jobs = set(self.store.execution_jobs(batch_token)) if batch_token else {r.job for r in self.store.records()}
            if self.platform is not None:
                self._run_jobs = {j for j in self._run_jobs if j.platform == self.platform}
            checked={}
            self._consecutive_failures={}
            self.platform_stops={}
            self._inactive_platforms=set()
            if live:
                from job_agent.store.automation import AutomationRepository
                limiter=RateLimiter(AutomationRepository(self.store),clock=self.clock,sleep=self.sleep,should_stop=should_stop)
            checked_cohorts=set()
            for record in self._rounds(should_stop,batch_token):
                if should_stop():
                    break
                job = record.job
                if (self.old_cutoff is not None and job.platform not in checked_cohorts
                        and self.store.identity(job)['id'] > self.old_cutoff):
                    checked_cohorts.add(job.platform)
                    if any(j['platform'] == job.platform and j['id'] <= self.old_cutoff
                           for j in self.store.daily_candidates(cfg, cutoff=self.old_cutoff)):
                        # A deferred old job blocks only its own platform's new cohort.
                        self._inactive_platforms.add(job.platform)
                        continue
                if batch_token and job not in (self.store.execution_jobs(batch_token) if hasattr(self.store, 'execution_jobs') else self.store.batch_jobs(batch_token)):
                    continue
                from job_agent.runtime_policy import describe
                if any(not describe(r.reason).known for r in self.store.records() if r.job in self._run_jobs):
                    # Unknown persisted reasons require diagnosis, even with stop_on_unverified=False.
                    break
                if record.status != Status.PENDING:
                    continue
                if any(r.reason == Reason.TASK_SPACE and
                       (r.job in self._run_jobs if self.platform is not None else
                        not batch_token or r.job in self.store.batch_jobs(batch_token)) for r in self.store.records()):
                    break
                if self._fit_blocked(job):
                    self.store.update(job, Status.PENDING, Reason.FIT_BLOCKED)
                    continue
                pauses = self.store.paused_platforms()
                if job.platform in pauses:
                    from job_agent.platforms.pause import pause_status
                    self.store.update(job, Status.PENDING, Reason(pause_status(pauses[job.platform])))
                    continue
                pcfg = cfg.platforms[job.platform]
                if self._followup:
                    pcfg = pcfg.model_copy(update={'attachment_name':''})
                if not pcfg.enabled:
                    self._inactive_platforms.add(job.platform)
                    self.store.update(job, Status.PENDING, Reason.DISABLED)
                    continue
                if self._followup:
                    from job_agent.store.followup import used_today
                    if used_today(self.store,cfg,self.clock()) >= self._followup.daily_limit:
                        self.store.update(job,Status.PENDING,Reason.DAILY_LIMIT)
                        continue
                resume_hold = resume_block_reason(job.platform, pcfg) if live else None
                if resume_hold:
                    # No browser, attempt timestamp or external effect for a capability hold.
                    self.store.update(job, Status.PENDING, resume_hold)
                    continue
                attempted = self.store.attempt_times(job.platform)
                # Persisted interval survives restarts; defer until the next platform deadline.
                deadline = 0 if live else max(attempted, default=0) + pcfg.interval_seconds
                if self.clock() < deadline:
                    self._retry.append(record)
                    self._retry_due[job.platform] = deadline
                    continue
                with ExitStack() as locks:
                    if live:
                        if job.platform not in busy_platforms:
                            try:
                                locks.enter_context(platform_lock(job.platform))
                                busy_attempts.pop(job.platform, None)
                            except PlatformBusy:
                                attempts = busy_attempts.get(job.platform, 0) + 1
                                busy_attempts[job.platform] = attempts
                                if attempts < 20:
                                    self._retry.append(record)
                                    self._retry_due[job.platform] = self.clock() + 3.0
                                    continue
                                busy_platforms.add(job.platform)
                        if job.platform in busy_platforms:
                            self._inactive_platforms.add(job.platform)
                            self.store.update(job,Status.PENDING,Reason.PLATFORM_BUSY)
                            continue
                        if self.safety is None: raise ValueError('Live delivery requires session safety preflight')
                        if job.platform not in checked:
                            try:
                                self.safety.require(job.platform)
                                checked[job.platform]=''
                            except RateDeferred as error:
                                checked[job.platform]=error.code
                        if checked[job.platform]:
                            self._inactive_platforms.add(job.platform)
                            code=checked[job.platform]
                            self.store.update(job,Status.PENDING,Reason(code))
                            continue
                    rows = [r for r in self.store.records() if r.job.platform == job.platform]
                    if any(((cfg.stop_on_unverified and r.status == Status.UNVERIFIED) or r.reason == Reason.RISK_CONTROL or (r.reason == Reason.LOGIN_REQUIRED and r.status != Status.PENDING))
                           and (not batch_token or r.job in self.store.batch_jobs(batch_token)) for r in rows):
                        continue
                    if should_stop():
                        break
                    if live:
                        try:
                            limiter.peek(job.platform,'delivery',delivery_policy(cfg, job.platform, self.clock()),history=attempted)
                        except RateDeferred as error:
                            if error.code=='stopped':break
                            if error.code=='cooldown':
                                self._retry.append(record)
                                self._retry_due[job.platform] = error.retry_at if error.retry_at is not None else self.clock() + 2.0
                                continue
                            self.store.update(job,Status.PENDING,Reason(error.code))
                            continue
                    from job_agent.engine.freshness import check as check_freshness
                    ok = check_freshness(self, job, space_name, keep_open=live)
                    kept_open = live and ok and getattr(self.adapters.get(job.platform), "page", None) is not None
                    if not ok:
                        continue
                    delivery_owns_page = False
                    try:
                        day = lambda ts: datetime.fromtimestamp(ts, ZoneInfo(cfg.timezone)).date()
                        limit = effective_limit(cfg, job.platform, self.clock())
                        if limit is not None and sum(day(at) == day(self.clock()) for at in attempted) >= limit:
                            self.store.update(job, Status.PENDING, Reason.DAILY_LIMIT)
                            continue
                        if live:
                            try:
                                limiter.acquire(job.platform,'delivery',delivery_policy(cfg, job.platform, self.clock()),history=attempted,block=False)
                            except RateDeferred as error:
                                if error.code=='stopped':break
                                if error.code=='cooldown':
                                    self._retry.append(record)
                                    self._retry_due[job.platform] = error.retry_at if error.retry_at is not None else self.clock() + 2.0
                                    continue
                                self.store.update(job,Status.PENDING,Reason(error.code))
                                continue
                        delivery_owns_page = True
                        if kept_open:
                            self._deliver(job, pcfg, space_name, already_open=True)
                        else:
                            self._deliver(job, pcfg, space_name)
                    finally:
                        if kept_open and not delivery_owns_page:
                            self.adapters[job.platform].close()

            return self.store.records()

    def _rounds(self, should_stop, batch_token=None):
        allowed=set(self.store.execution_jobs(batch_token)) if batch_token else None
        pending = [r for r in self.store.records() if r.status==Status.PENDING and (allowed is None or r.job in allowed)
                   and (self.platform is None or r.job.platform == self.platform)]
        while pending and not should_stop():
            groups = {}
            for record in pending:
                groups.setdefault(record.job.platform, []).append(record)
            platforms = list(groups)
            self.random.shuffle(platforms)
            self._retry = []
            self._retry_due = {}
            for platform in platforms:
                yield groups[platform].pop(0)
            pending = [r for r in self._retry + [r for rows in groups.values() for r in rows]
                       if r.job.platform not in getattr(self,'_inactive_platforms',set())]
            if pending and not should_stop():
                # Ready platforms proceed immediately. Otherwise wake at the nearest
                # deadline, checking cooperative stop at least every two seconds.
                now = self.clock()
                nearest = min(self._retry_due.get(r.job.platform, now) for r in pending)
                if nearest is not None and nearest > now:
                    self.sleep(min(2.0, nearest - now))

    def _record_outcome(self, job, status, reason, attempted_at=None, *, error_detail=''):
        # Add the batch stop to the original outcome write: no duplicate history or alerts.
        if reason==Reason.DAILY_LIMIT:
            self._inactive_platforms.add(job.platform)
            self.platform_stops[job.platform]='daily_limit'
        if status==Status.SENT:
            self._consecutive_failures[job.platform]=0
        elif status in {Status.UNVERIFIED,Status.FAILED} and reason!=Reason.INTERRUPTED:
            count=self._consecutive_failures.get(job.platform,0)+1
            self._consecutive_failures[job.platform]=count
            if count>=self.settings.max_consecutive_unverified:
                self._inactive_platforms.add(job.platform)
                self.platform_stops[job.platform]='consecutive_unverified_stop'
                error_detail=(error_detail+'; consecutive_unverified_stop').lstrip('; ')
        self.store.update(job,status,reason,attempted_at,error_detail=error_detail)

    def _fit_blocked(self, job):
        if not self.settings.fit:
            return False
        from job_agent.domain.fit import screen
        row = self.store.identity(job) if hasattr(self.store, 'identity') else None
        return not row or row.get('deleted_at') is not None or bool(screen(row, self.settings))

    def _deliver(self, job, cfg, space_name, *, already_open=False):
        adapter = self.adapters.get(job.platform)
        effect = False
        opened = already_open and not self.settings.dry_run
        checking_applied = False
        try:
            if adapter is None:
                self._record_outcome(job, Status.FAILED, Reason.NOT_IMPLEMENTED)
                return
            space = self.spaces.ensure(space_name)
            if self.preflight.task_space_valid(space) is not True:
                self._record_outcome(job, Status.FAILED, Reason.TASK_SPACE)
                return
            if not self.settings.dry_run:
                opened = True
                if not already_open:
                    adapter.open_job(job, space)
                if hasattr(adapter, "page") and hasattr(adapter.page,"read_detail"): adapter.page.read_detail()
            if self.preflight.logged_in(job.platform, space) is not True:
                self._record_outcome(job, Status.FAILED, Reason.LOGIN_REQUIRED)
                return
            if cfg.attachment_name and (self.settings.dry_run or spec_for(job.platform).preflight_attachment) and self.preflight.attachment_matches(job.platform, cfg.attachment_name) is not True:
                self._record_outcome(job, Status.FAILED, Reason.ATTACHMENT)
                return
            if not opened:
                opened = True
                adapter.open_job(job, space)
            if not self.settings.dry_run:
                from job_agent.platforms.hr import enrich_open_job
                enrich_open_job(self.store, job, adapter.page)
                if hasattr(adapter,'bind_identity'):
                    adapter.bind_identity(self.store.identity(job))
            followup = getattr(self,'_followup',None)
            if followup:
                from job_agent.store.followup import execution_allowed
                if not execution_allowed(self.store,job,self.settings,self.clock(),self._batch_token):
                    self._record_outcome(job,Status.SKIPPED,Reason.FOLLOWUP_INELIGIBLE)
                    return
                if hasattr(adapter,'bind_delivery_kind'):
                    adapter.bind_delivery_kind('followup')
            if not followup and self.store.duplicate_for(job, self.settings.cooldown, self.clock()):
                self._record_outcome(job, Status.SKIPPED, Reason.COOLDOWN)
                return
            checking_applied = True
            applied = adapter.check_applied()
            checking_applied = False
            if followup and applied is not True:
                self._record_outcome(job,Status.SKIPPED,Reason.FOLLOWUP_INELIGIBLE)
                return
            if applied is True and not followup:
                self._record_outcome(job, Status.SKIPPED, Reason.ALREADY_APPLIED)
                return
            if applied is not False and not followup:
                self._record_outcome(job, Status.UNVERIFIED, Reason.RECEIPT_UNKNOWN)
                return
            if followup:
                from job_agent.store.followup import execution_allowed
                if not execution_allowed(self.store,job,self.settings,self.clock(),self._batch_token):
                    self._record_outcome(job,Status.SKIPPED,Reason.FOLLOWUP_INELIGIBLE)
                    return
            greeting = (self.store.execution_greeting(job) if hasattr(self.store, 'execution_greeting')
                                  else prepare_greeting(job.platform, cfg.greeting, cfg.greeting_newline_separator, paragraph_separator=cfg.greeting_paragraph_separator, greeting_mode=cfg.greeting_mode))
            if self.settings.prepend_hr_name and cfg.greeting_mode == 'send_message' and greeting:
                stored = self.store.identity(job) if hasattr(self.store, 'identity') else {}
                extra = getattr(job, 'extra', None) or {}
                hr_name = getattr(job, 'hr_name', '') or extra.get('hr_name') or (stored or {}).get('hr_name', '')
                hr_title = getattr(job, 'hr_title', '') or extra.get('hr_title') or (stored or {}).get('hr_title', '')
                greeting = apply_hr_salutation(greeting, hr_name, hr_title=hr_title,
                    max_length=cfg.greeting_max_length, settings=getattr(adapter, 'salutation', None))
            if self._fit_blocked(job):
                self.store.update(job, Status.PENDING, Reason.FIT_BLOCKED)
                return
            # Commit BEFORE the first possible external effect. Crash cannot become a retry.
            if not followup:
                if not self.store.reserve_effect(job, self.settings.cooldown, self.clock()):
                    return
            else:
                self._record_outcome(job, Status.UNVERIFIED, Reason.INTERRUPTED, self.clock())
            effect = True
            if hasattr(adapter,'bind_resume_recorder'):
                adapter.bind_resume_recorder(lambda selection:self.store.record_resume_selection(job,selection))
            adapter.send_greeting(greeting)
            if cfg.attachment_name and adapter.choose_attachment(cfg.attachment_name) is not True:
                if spec_for(job.platform).supports_application_receipt and getattr(adapter, 'application_receipt_at', None):
                    self._record_outcome(job, Status.SENT, Reason.APPLICATION_ATTACHMENT_UNKNOWN,
                        error_detail=f'原站申请时间: {adapter.application_receipt_at}')
                    return
                self._record_outcome(job, Status.UNVERIFIED, Reason.ATTACHMENT)
                return
            if adapter.confirm_receipt() is True:
                self._record_outcome(job, Status.SENT, Reason.NONE)
            elif spec_for(job.platform).supports_application_receipt and getattr(adapter,'application_receipt_at',None):
                # Settle the confirmed application; retain secondary receipt diagnostics.
                self._record_outcome(job, Status.SENT, Reason.APPLICATION_CONFIRMED,
                    error_detail=f'原站申请时间: {adapter.application_receipt_at}')
            else:
                self._record_outcome(job, Status.UNVERIFIED, Reason.RECEIPT_UNKNOWN)
        except Exception as exc:
            report_error(exc,platform=job.platform,stage='delivery',
                         alert=not self.store.dry_run and getattr(exc,'code','') not in {'risk_control','unexpected_redirect','login_required'})
            if getattr(exc,'code','') in {'not_started','agency_identity_unverified'}:
                # The adapter proved nothing was clicked; this is a skip, not an unknown outcome.
                reason=(Reason.AGENCY_IDENTITY_UNVERIFIED if getattr(exc,'code','')=='agency_identity_unverified'
                        else Reason.NOT_STARTED)
                self._record_outcome(job, Status.SKIPPED, reason, error_detail=str(exc)[:2000])
                return
            if getattr(exc,'code','') in {'risk_control','unexpected_redirect'} and self.safety is not None:
                # Keep the original unverified/effect boundary; persistence precedes notification.
                self.safety.repo.pause(job.platform,getattr(exc,'code'))
                try:self.safety.alert(job.platform,'risk_control')
                except Exception:pass
            elif getattr(exc,'code','') == 'risk_control':
                self.store.pause_platform(job.platform)
            if effect:
                code=getattr(exc,'code','')
                if (code != Reason.APPLICATION_ATTACHMENT_UNKNOWN.value
                        and spec_for(job.platform).supports_application_receipt
                        and getattr(adapter,'application_receipt_at',None)
                        and (code not in {'risk_control','login_required','task_space','space_unavailable','daily_limit'}
                             or getattr(adapter,'chat_attempted',False))):
                    self._record_outcome(job,Status.SENT,Reason.APPLICATION_CONFIRMED,
                        error_detail=f'原站申请时间: {adapter.application_receipt_at}; 完整回执未确认')
                elif code in {'risk_control','login_required','task_space','space_unavailable','daily_limit'}:
                    reason={'risk_control':Reason.RISK_CONTROL,'login_required':Reason.LOGIN_REQUIRED,
                            'task_space':Reason.TASK_SPACE,'space_unavailable':Reason.TASK_SPACE,
                            'daily_limit':Reason.DAILY_LIMIT}[code]
                    self._record_outcome(job,Status.UNVERIFIED,reason,error_detail=str(exc)[:2000])
                elif code == Reason.APPLICATION_ATTACHMENT_UNKNOWN.value:
                    self._record_outcome(job,Status.SENT,Reason.APPLICATION_ATTACHMENT_UNKNOWN,
                        error_detail=str(exc)[:2000])
                else:
                    self._record_outcome(job, Status.UNVERIFIED, Reason.EFFECT_ERROR, error_detail=str(exc)[:2000])
            elif getattr(exc, 'code', '') == 'daily_limit':
                self._record_outcome(job, Status.PENDING, Reason.DAILY_LIMIT, error_detail=str(exc)[:2000])
            elif getattr(exc, 'code', '') == 'job_unavailable':
                self._record_outcome(job, Status.SKIPPED, Reason.JOB_UNAVAILABLE, error_detail=str(exc)[:2000])
            elif getattr(exc, 'code', '') in {'space_unavailable', 'task_space'}:
                self._record_outcome(job, Status.FAILED, Reason.TASK_SPACE, error_detail=str(exc)[:2000])
            elif getattr(exc, 'code', '') in {'login_required', 'risk_control'}:
                reason = Reason.LOGIN_REQUIRED if exc.code == 'login_required' else Reason.RISK_CONTROL
                self._record_outcome(job, Status.FAILED, reason, error_detail=str(exc)[:2000])
            elif isinstance(exc, NotImplementedError):
                self._record_outcome(job, Status.FAILED, Reason.NOT_IMPLEMENTED, error_detail=str(exc)[:2000])
            elif checking_applied:
                self._record_outcome(job, Status.UNVERIFIED, Reason.RECEIPT_UNKNOWN, error_detail=str(exc)[:2000])
            else:
                self._record_outcome(job, Status.FAILED, Reason.PRECHECK_ERROR, error_detail=str(exc)[:2000])
        finally:
            if opened:
                try:
                    adapter.close()
                except Exception:
                    # Preserve this receipt and stop only this platform. Remaining
                    # jobs have had no effect and must not strand a confirmed batch.
                    self._inactive_platforms.add(job.platform)
                    for record in self.store.records():
                        if (record.job in self._run_jobs and record.job.platform == job.platform
                                and record.status == Status.PENDING):
                            self._record_outcome(record.job, Status.FAILED, Reason.PRECHECK_ERROR,
                                              error_detail='Temporary tab cleanup failed; platform stopped')
                    log.warning('Temporary tab cleanup failed platform=%s; platform stopped', job.platform)
