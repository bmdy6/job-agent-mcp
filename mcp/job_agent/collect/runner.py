"""Coordinate JobSource calls. Browser driver and SQLite are opaque interfaces."""
from job_agent.domain.fit import check_fit
from job_agent.platforms.pause import pause_status
from job_agent.observability import observed, report_error
from job_agent.browser.platform_lock import platform_lock, PlatformBusy
import random
import logging
import time
from job_agent.browser.base import Browser, BrowserError, SpaceUnavailable, PageTimeout
from job_agent.platforms.base import JobSource, SearchQuery, search_skip_counts
from job_agent.platforms.spec import spec_for
from job_agent.collect.filters import filter_reasons
from job_agent.collect.deadline import platform_deadline, CollectionTimeout
from job_agent.platforms.boss.pages import CollectionError as BossCollectionError
from job_agent.platforms.liepin.pages import CollectionError as LiepinCollectionError
from job_agent.platforms.job51.pages import CollectionError as Job51CollectionError
from job_agent.platforms.zhilian.pages import CollectionError as ZhilianCollectionError
from job_agent.engine.rate import RateDeferred


log = logging.getLogger(__name__)


class DetailBudget:
    """One admission path for fresh rows and durable catch-up, per platform/run."""
    @staticmethod
    def limits(settings, platform):
        per_page = settings.details_per_page if settings.fetch_jd else 0
        limit = settings.platforms[platform].daily_page_limit * per_page
        return dict(per_page=per_page, cycle_limit=limit, backlog_only_limit=limit)

    def __init__(self, settings, platform):
        self.bounds = self.limits(settings, platform)
        self.current_ids, self.selected = set(), {}
        self.page_count = 0

    def begin_page(self):
        self.page_count = 0

    def _admit(self, listing):
        identity = listing.platform_job_id
        if identity in self.selected or len(self.selected) >= self.bounds['cycle_limit']:
            return False
        self.selected[identity] = listing
        return True

    def current(self, listing, eligible):
        identity = listing.platform_job_id
        duplicate = identity in self.current_ids
        self.current_ids.add(identity)
        if (eligible and not duplicate and self.page_count < self.bounds['per_page']
                and self._admit(listing)):
            self.page_count += 1

    def backlog(self, listings):
        for listing in listings:
            # Rows seen this run cannot bypass their page cap through catch-up.
            if listing.platform_job_id not in self.current_ids:
                self._admit(listing)


class Collector:
    def __init__(self, browser: Browser, sources: list[JobSource], repository, settings, *,
                 clock=time.time, sleep=time.sleep, alert=lambda *args: None, safety=None, limiter=None, seed=None):
        self.browser, self.sources, self.repo, self.settings = browser, sources, repository, settings
        self.clock, self.sleep, self.alert = clock, sleep, alert
        self.repo.clock = clock
        self.random=random.Random(seed)
        self._due={}
        self.safety,self.limiter=safety,limiter

    def _visit(self, platform):
        if self.limiter is not None:
            self.limiter.acquire(platform,'collect',self.settings.rate_policy(platform),block=False)
            self.repo.visited(platform)
            return
        last = self.repo.last_visit(platform)
        if platform not in self._due:
            self._due[platform]=0 if last is None else last+self.random.uniform(*self.settings.interval_seconds)
        if self.clock()<self._due[platform]: raise RateDeferred('cooldown')
        self.repo.visited(platform)
        self._due[platform]=self.clock()+self.random.uniform(*self.settings.interval_seconds)

    def _platform(self, source, space, result):
        if hasattr(source, 'search_session'):
            with source.search_session() as session:
                yield from self._platform_pages(session, space, result)
        else:
            yield from self._platform_pages(source, space, result)

    def _platform_pages(self, source, space, result):
        name = source.platform
        options = self.settings.platforms.get(name)
        keywords = options.keywords if options and options.keywords else self.settings.keywords
        self.repo.begin_cycle(name, keywords, self.settings.cities, refresh_daily=self.settings.refresh_daily)
        details = DetailBudget(self.settings, name)
        result['detail_budget'] = details.bounds
        limited = False
        limit = self.settings.platforms[name].daily_page_limit
        policy = self.settings.rate_policy(name)
        list_operation_limit = max(1, min(policy.hourly_limit, policy.daily_limit if policy.daily_limit is not None else policy.hourly_limit) // 2)
        for keyword in keywords:
            for city in self.settings.cities:
                while True:
                    # Reserve part of a bounded cycle for JD reads after saving lists.
                    if self.settings.fetch_jd and result['pages'] and (
                            result.get('remaining_budget', float('inf')) <= result['timeout_seconds'] / 2 + policy.interval_seconds[1]
                            or (self.limiter is not None and result['pages'] >= list_operation_limit)):
                        result['lists_deferred'] = True
                        limited = True
                        break
                    page = self.repo.next_page(name, keyword, city)
                    if page is None:
                        break
                    query = SearchQuery(keyword, city, page, self.settings.filters.salary_min_k)
                    cost = source.search_page_cost(query) if hasattr(source, 'search_page_cost') else 1
                    if not self.repo.reserve_page(name, limit, cost):
                        result['limited'] = True
                        limited = True
                        break
                    yield
                    result['pages'] += cost
                    result['last_page'] = page
                    try:
                        steps=None
                        if hasattr(source, 'search_steps'):
                            steps=source.search_steps(space,query)
                            while True:
                                try: next(steps)
                                except StopIteration as done:
                                    listings=done.value
                                    break
                                yield
                        else:
                            listings = source.search(space, query)
                    finally:
                        if steps is not None: steps.close()
                        # Internal pagination may have visited again after _visit.
                        self.repo.visited(name)
                    result['skipped_rows'] = result.get('skipped_rows', 0) + getattr(source, 'skipped_rows', 0)
                    counts = search_skip_counts(source)
                    if counts is not None:
                        totals = result.setdefault('skip_reasons', dict.fromkeys(counts, 0))
                        for reason, count in counts.items():
                            totals[reason] += count
                        log.info('collection_page platform=%s stage=parse_search skipped_rows=%s skip_reasons=%s',
                                 spec_for(name).name, sum(counts.values()), counts)
                    self.repo.error(name, '')
                    details.begin_page()
                    for listing in listings:
                        if listing.platform != name or not listing.platform_job_id:
                            raise ValueError('JobSource returned invalid identity')
                        if check_fit(listing, self.settings.filters.fit, listing=True):
                            result['filtered'] += 1
                            result['jobs'] += 1
                            continue
                        reasons = filter_reasons(listing, self.settings.filters)
                        existed = self.repo.contains(listing)
                        job = self.repo.ingest(listing, reasons)
                        result['new' if not existed else 'refreshed'] += 1
                        result['jobs'] += 1
                        result['filtered'] += bool(reasons)
                        details.current(listing, (not reasons or self.settings.refresh_daily)
                                        and (not job['jd'] or not job['hr_name']))
                    self.repo.complete(name, query, done=not listings or self.settings.refresh_daily)
                    if not listings or self.settings.refresh_daily:
                        break
                if limited: break
            if limited: break
        # Commit list cursors before optional details; slow detail reads must not
        # keep every query stuck on page one. Missing JDs remain eligible later.
        if details.bounds['cycle_limit']:
            backlog = self.repo.pending_details(name, include_filtered=self.settings.refresh_daily,
                limit=details.bounds['cycle_limit'] + len(details.current_ids))
            # Fresh candidates first; catch-up spends only the same remaining cap.
            details.backlog([j for j in backlog if not check_fit(j, self.settings.filters.fit, listing=True)])
        result['details_selected'] = len(details.selected)
        consecutive_errors = 0
        for listing in details.selected.values():
            yield
            try:
                jd = source.detail(space, listing)
            except BrowserError as error:
                # Authentication, safety, structure and infrastructure failures
                # still propagate to the platform-level handler.
                if isinstance(error, (SpaceUnavailable, CollectionTimeout,
                                      BossCollectionError, LiepinCollectionError,
                                      Job51CollectionError, ZhilianCollectionError)) or error.code in {
                        'risk_control', 'unexpected_redirect', 'login_required',
                        'login_expired', 'auth_required', 'space_unavailable',
                        'task_space', 'ego_cli_unavailable', 'ego_connection_error',
                        'ego_startup_failed'}:
                    raise
                result['detail_errors'] = result.get('detail_errors', 0) + 1
                if isinstance(error, PageTimeout):
                    result['detail_timeouts'] = result.get('detail_timeouts', 0) + 1
                if not result['details']:
                    result['detail_degraded'] = True
                self.repo.defer_detail(listing, error.code)
                consecutive_errors += 1
                log.warning('detail error platform=%s job=%s code=%s consecutive=%s',
                            name, listing.platform_job_id, error.code, consecutive_errors)
                if consecutive_errors >= 3:
                    result['detail_degraded'] = True
                    result['detail_abort_reason'] = 'consecutive_detail_errors'
                    break
                continue
            consecutive_errors = 0
            if jd:
                self.repo.set_jd(listing, jd)
                result['details'] += 1
                result.pop('detail_degraded', None)

    @observed('collection')
    def run(self):
        from job_agent.service.automation import hold
        result = {'platforms': {}, 'failed': 0}
        if deferred := hold('collect'):
            return {**result, **deferred, 'stopped': True}
        active = {}
        platform_locks = {}
        def release_lock(name):
            lock = platform_locks.pop(name, None)
            if lock is not None:
                lock.__exit__(None, None, None)
        def failed(name, stats, error):
            report_error(error,platform=name,stage='collection',alert=False)
            code=getattr(error,'code',type(error).__name__)
            if code in {'risk_control','unexpected_redirect'} and self.safety is not None:
                self.safety.repo.pause(name,code)
            elif code=='risk_control':
                self.repo.store.pause_platform(name,code)
            stats['error']=code
            if getattr(error,'alert_failed',False): stats['alert_failed']=True
            result['failed']+=1
            self.repo.error(name,code)
            try:
                from job_agent.observability import NON_ALERT_CODES
                if code in NON_ALERT_CODES:
                    pass  # Stopped early, not stopped: jobs already saved are still delivered.
                elif not isinstance(error,RateDeferred) or code=='risk_control': self.alert(name,code)
            except Exception: stats['alert_failed']=True
        with self.repo.exclusive() as acquired:
            if not acquired: return {**result,'busy':True}
            try:
                for source in self.sources:
                    if deferred := hold('collect'):
                        return {**result, **deferred, 'stopped': True}
                    name=source.platform
                    options=self.settings.platforms.get(name)
                    if not options or not options.enabled: continue
                    stats=result['platforms'][name]=dict(pages=0,jobs=0,new=0,refreshed=0,filtered=0,details=0,operations=0)
                    pauses = self.repo.store.paused_platforms()
                    if name in pauses:
                        stats['error']=pause_status(pauses[name])
                        result['failed']+=1
                        continue
                    budget=self.settings.timeout_seconds(name)
                    stats["timeout_seconds"]=budget
                    try:
                        lock = platform_lock(name)
                        lock.__enter__()
                        platform_locks[name] = lock
                    except PlatformBusy:
                        stats["error"]="platform_busy"
                        continue
                    started=time.monotonic()
                    try:
                        with platform_deadline(budget):
                            if self.safety is not None and spec_for(name).collection_requires_login:
                                self.safety.require(name)
                            space=self.browser.space(self.settings.task_space_name)
                            gen=self._platform(source,space,stats)
                            next(gen)
                            active[name]=(gen,stats,budget-(time.monotonic()-started))
                    except StopIteration:
                        release_lock(name)
                    except Exception as error:
                        release_lock(name)
                        failed(name,stats,error)
                        if isinstance(error,SpaceUnavailable):
                            result['stopped']=True
                            return result
                while active:
                    order=list(active)
                    self.random.shuffle(order)
                    progressed=False
                    for name in order:
                        if deferred := hold('collect'):
                            return {**result, **deferred, 'stopped': True}
                        gen,stats,budget=active[name]
                        started=time.monotonic()
                        stats['remaining_budget'] = budget
                        try:
                            # Leave the configured margin for an in-flight read/cleanup.
                            # Waiting at the normal rate is healthy, not a timeout.
                            if stats['operations'] and budget <= self.settings.timeout_margin_seconds:
                                stats['budget_exhausted'] = True
                                gen.close()
                                active.pop(name)
                                release_lock(name)
                                progressed = True
                                continue
                            with platform_deadline(budget):
                                self._visit(name)
                                stats['operations'] += 1
                                next(gen)
                            active[name]=(gen,stats,budget-(time.monotonic()-started))
                            progressed=True
                        except StopIteration:
                            active.pop(name)
                            release_lock(name)
                            progressed=True
                        except RateDeferred as error:
                            if error.code=='cooldown':
                                active[name]=(gen,stats,budget-(time.monotonic()-started)-.25)
                                continue
                            failed(name,stats,error)
                            gen.close()
                            active.pop(name)
                            release_lock(name)
                        except Exception as error:
                            failed(name,stats,error)
                            gen.close()
                            active.pop(name)
                            release_lock(name)
                            if isinstance(error,SpaceUnavailable):
                                result['stopped']=True
                                return result
                    if active and not progressed: self.sleep(.25)
            finally:
                try:
                    for gen,_,_ in active.values(): gen.close()
                finally:
                    for name in list(platform_locks): release_lock(name)
        return result
