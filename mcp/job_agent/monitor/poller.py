"""Read-only polling coordinator. Sources own temporary pages; Browser owns space."""
from job_agent.notification_topics import classify
from job_agent.user_action import account_action, account_reason, rearm_account_actions, SESSION_REASONS
from job_agent.observability import observed, report_error
from job_agent.browser.platform_lock import platform_lock, PlatformBusy
from job_agent.engine.rate import RateDeferred
import fcntl
import os
import time
import logging
import sqlite3
from job_agent.browser.base import Browser, SpaceUnavailable
from job_agent.platforms.base import ReplySource
from job_agent.config import job_agent_home
import job_agent.notify as notify
from job_agent.monitor.config import MonitorSettings
from job_agent.monitor.repository import ingest
from job_agent.monitor.notifications import poll_replies
from job_agent.monitor.delta import ConversationCursor
from job_agent.monitor.diagnostics import failure, alert_body

class Monitor:
    def __init__(self, browser: Browser, sources: list[ReplySource], store, config, settings=None, *, safety=None,limiter=None):
        self.browser, self.sources, self.store, self.config = browser, sources, store, config
        self.settings = settings or config.engine.monitor
        self.safety,self.limiter=safety,limiter
        self.paused = set()
        self.login_retry_at: dict[str, float] = {}
        self.stopped = False
        self.home = job_agent_home()
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _save(self):
        with self.store.transaction():
            self.store.save_monitor_state(self.state)

    def _failure(self, platform, kind, *, stage='fetch', reason_code=None, increment=True):
        state = self.state.setdefault(platform, {})
        state.update(count=state.get('count', 0) + int(increment), kind=kind,
                     stage=stage, reason_code=reason_code or kind)
        if increment or not state.get('last_failure_at'):
            state['last_failure_at'] = time.time()
        key = stage + ':' + state['reason_code']
        receipts = state.setdefault('reason_notified', {})
        # Migrate old coarse receipts without repeating the same generic alert.
        migrated = not receipts and state.get('notified') and 'stage' not in state.get('last_failure', {})
        if migrated:
            receipts[key] = list(state['notified'])
        state['notified'] = receipts.setdefault(key, [])
        state['last_failure'] = dict(stage=stage, reason_code=state['reason_code'], at=state['last_failure_at'],
                                     error_message=state.get('error_message', ''))
        self._save()
        if not self.config.notify.enabled:
            return

        action = None
        requires_account_action = account_reason(platform, state['reason_code'])
        channels = self.config.notify.channels
        has_telegram = any(channel.enabled and channel.type == 'telegram' for channel in channels.values())
        if requires_account_action and has_telegram:
            try:
                action = account_action(self.config, self.store, platform, state['reason_code'],
                                        impact='机器人暂时无法读取该平台的新 HR 消息。',
                                        space=self.settings.task_space_name, at=state['last_failure_at'])
            except (OSError, sqlite3.Error):
                logging.getLogger(__name__).warning('account alert registration unavailable platform=%s', platform)
            if migrated and action:
                receipts[action[0]] = [name for name in state['notified']
                                       if name in channels and channels[name].type == 'telegram']
                self._save()
        below_threshold = kind == 'fetch' and state['count'] < self.settings.for_platform(platform).failure_threshold
        for name, channel in channels.items():
            if not channel.enabled:
                continue
            if requires_account_action and channel.type == 'telegram':
                if not action:
                    continue
                incident, title, body = action
                notified = receipts.setdefault(incident, [])
                if name in notified:
                    continue
                outcome = notify.send_one(channel, title, body, topic='user_action',
                                          notify_settings=self.config.notify, dedupe_key=incident, keep_failed=True)
            else:
                notified = state['notified']
                if below_threshold or name in notified:
                    continue
                outcome = notify.send_one(channel, 'job-agent 监听告警', alert_body(platform, state),
                                          topic=classify('user','',state['reason_code'],user_required=self.config.ops.rules.user_required),
                                          notify_settings=self.config.notify)
            if outcome['success'] and not outcome.get('suppressed'):
                notified.append(name)
                self._save()

    def _success(self, platform):
        self.paused.discard(platform)
        self.login_retry_at.pop(platform, None)
        state = self.state.setdefault(platform, {})
        state.setdefault('kind', 'fetch')
        if isinstance(state.get('last_failure'), dict) and state.get('error_message'):
            state['last_failure'].setdefault('error_message', state['error_message'])
        state.update(stage='complete', reason_code='ok', error_message='',
                     busy_since=None, busy_count=0, busy_starved=False)
        pending = state.setdefault('recovery_pending', [])
        rearm_account_actions(self.store, platform, SESSION_REASONS, space=self.settings.task_space_name)
        if state.get('count', 0):
            for name in state.get('notified', []) + [n for names in state.get('reason_notified', {}).values() for n in names]:
                if name not in pending:
                    pending.append(name)
            state.update(count=0, notified=[], reason_notified={})
        state['last_success_at'] = time.time()
        self._save()
        if self.config.notify.enabled:
            for name in list(pending):
                channel = self.config.notify.channels.get(name)
                if channel and channel.enabled:
                    outcome = notify.send_one(channel, 'job-agent 监听已恢复', alert_body(platform, state, recovered=True),topic='alert',notify_settings=self.config.notify)
                    if outcome['success']:
                        pending.remove(name)
                        self._save()

    def _diagnostics(self, platform, row):
        state = self.state.setdefault(platform, {})
        row.update(consecutive_failures=state.get('count', 0),
                   last_success_at=state.get('last_success_at'), last_failure=state.get('last_failure'),
                   busy_since=state.get('busy_since'), busy_count=state.get('busy_count',0),
                   busy_starved=state.get('busy_starved',False))
        if row['status'] != 'not_due':
            state['last_poll_summary'] = {key: row[key] for key in (
                'at','status','listed_conversations','fetched_events','ingested_events','dropped_or_unmatched',
                'raw_messages','filtered_events','parse_failures','filtered_conversations','selected','fetch_completed')}
            self._save()

    @observed('monitor', fresh=True)
    def poll_once(self, *, scheduled=False):
        result = {'sent': 0, 'failed': 0, 'skipped': 0, 'added': 0, 'platforms': {}}
        from job_agent.service.automation import hold
        if deferred := hold('monitor'):
            return {**result, **deferred}
        fd = os.open(self.home/'monitor.lock', os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {**result, 'busy': True}
            self.state = self.store.monitor_state()
            if self.stopped:
                return result
            # A persisted pause belongs to the platform, not just the collection
            # or delivery worker. Snapshot before obtaining a browser space; a
            # pause present at the start stays effective for this whole poll.
            from job_agent.service.safety import try_auto_resume_paused_platforms
            try_auto_resume_paused_platforms(self.store, self.config)
            shared_pauses = self.store.paused_platforms()
            sources = [s for s in self.sources if self.settings.enabled(s.platform)]
            now = time.time()
            def due(source):
                previous = self.state.get(source.platform, {}).get('last_poll_at')
                interval = self.settings.for_platform(source.platform).interval_at(now, self.config.engine.timezone)
                return not scheduled or previous is None or now >= previous + interval * 60
            from job_agent.config.monitor import in_hours
            def login_probe_due(source):
                return (now >= self.login_retry_at.get(source.platform, float('inf'))
                        and in_hours(self.settings.for_platform(source.platform).allowed_hours,
                                     now, self.config.engine.timezone))
            space = None
            if not self.sources or any(due(s) and s.platform not in shared_pauses and (s.platform not in self.paused or login_probe_due(s)) for s in sources):
                try:
                    space = self.browser.space(self.settings.task_space_name)
                except SpaceUnavailable as error:
                    report_error(error,stage='resolve_space',alert=False)
                    self.stopped = True
                    self._failure('space', 'space', stage='resolve_space', reason_code='task_space')
                    return {**result, 'failed': 1, 'stopped': True}
                if self.state.get('space', {}).get('count') or self.state.get('space', {}).get('recovery_pending'):
                    self._success('space')
            model_budget=self.config.engine.monitor.classification_model_limit
            for source in sources:
                if deferred := hold('monitor'):
                    return {**result, **deferred}
                row = dict(fetched=0, added=0, status='ok', at=time.time(), listed_conversations=0,
                           fetched_events=0, ingested_events=0, dropped_or_unmatched=0,
                           raw_messages=0, filtered_events=0, parse_failures=0, filtered_conversations=0, selected=0,
                           fetch_completed=False)
                result['platforms'][source.platform] = row
                if not due(source):
                    row['status'] = 'not_due'
                    self._diagnostics(source.platform, row)
                    continue
                options = self.settings.for_platform(source.platform)
                # Re-read immediately before the source so a pause created by
                # another worker during this poll is respected as well.
                shared_pauses.update(self.store.paused_platforms())
                if source.platform in shared_pauses:
                    row['status'] = 'risk_control_paused' if shared_pauses[source.platform] == 'risk_control' else 'platform_paused'
                    from job_agent.platforms.pause import pause_status
                    row['pause_reason'] = pause_status(shared_pauses[source.platform])
                    row['detail'] = '本地持久暂停，本轮未访问原站；不代表登录失效'
                    logging.getLogger(__name__).info('platform=%s fetched=0 added=0 status=%s', source.platform, row['status'])
                    state = self.state.get(source.platform, {})
                    if state.get('kind') == 'risk' and state.get('count'):
                        self._failure(source.platform, 'risk', stage=state.get('stage', 'fetch'),
                                      reason_code=state.get('reason_code', 'risk_control'), increment=False)
                    self._diagnostics(source.platform, row)
                    continue
                if source.platform in self.paused and not login_probe_due(source):
                    # Retry alert delivery without touching logged-out platform.
                    state = self.state.get(source.platform, {})
                    self._failure(source.platform, 'login', stage=state.get('stage', 'fetch'), reason_code=state.get('reason_code', 'login_required'), increment=False)
                    self._diagnostics(source.platform, row)
                    row['status'] = 'login_paused'
                    logging.getLogger(__name__).info('platform=%s fetched=0 added=0 status=login_paused', source.platform)
                    continue
                from job_agent.config.monitor import in_hours
                if self.limiter is not None and not in_hours(options.allowed_hours, time.time(), self.config.engine.timezone):
                    # Outside the configured hours the monitor does not open the site,
                    # so a session check here would only produce night-time noise.
                    row['status'] = 'outside_hours'
                    self._diagnostics(source.platform, row)
                    continue
                ownership = platform_lock(source.platform)
                try:
                    ownership.__enter__()
                except PlatformBusy:
                    row["status"] = "platform_busy"
                    state = self.state.setdefault(source.platform,{})
                    at=time.time()
                    state.setdefault('busy_since',at)
                    if state['busy_since'] is None:state['busy_since']=at
                    state['busy_count']=state.get('busy_count',0)+1
                    threshold=max(1800,3*options.interval_at(at,self.config.engine.timezone)*60)
                    state['busy_starved']=at-state['busy_since']>=threshold
                    # Yield until the normal cadence; never spin on the platform lock.
                    state['last_poll_at']=at
                    self._diagnostics(source.platform,row)
                    result["skipped"] += 1
                    continue
                phase = 'session_preflight'
                cursor = None
                previous_poll = self.state.get(source.platform, {}).get('last_poll_at')
                try:
                    self.paused.discard(source.platform)
                    self.state.setdefault(source.platform, {})['last_poll_at'] = time.time()
                    self._save()
                    if self.safety is not None:
                        self.safety.require(source.platform)
                    phase = 'rate_limit'
                    if self.limiter is not None:
                        policy=self.config.engine.platforms[source.platform].rate_policy()
                        # MonitorHours also permits 24:00. It has already been
                        # validated; RatePolicy.allowed compares clock endpoints.
                        policy=policy.model_copy(update={'allowed_hours':options.allowed_hours, 'allowed_windows':[], 'daily_limit':None})
                        self.limiter.acquire(source.platform,'monitor',policy,block=False)
                    phase = 'fetch'
                    cursor = ConversationCursor(self.store, source.platform, options.backfill_hours)
                    # Expanding a configured backfill must reach the parser as
                    # well as notification filtering, without resetting summaries.
                    notification_policy = self.store.monitor_policy() or {}
                    activated = notification_policy.get('activated_at')
                    if isinstance(activated, (int, float)):
                        cursor.since = min(cursor.since, activated - options.backfill_hours * 3600)
                    if source.platform == 'boss':
                        from datetime import datetime
                        from zoneinfo import ZoneInfo
                        day = datetime.now(ZoneInfo(self.config.engine.timezone)).date().isoformat()
                        cursor.daily_scan = self.state.get('boss', {}).get('scan_day') != day
                    events = source.fetch(space, since=cursor.since, cursor=cursor)
                    row.update(cursor.stats())
                    row['fetched'] = len(events)
                    row.update(fetched_events=len(events), fetch_completed=True)
                    if not events:
                        row['detail'] = ('解析或过滤后无事件' if row['raw_messages'] or row['parse_failures']
                                         or row['filtered_conversations'] else
                                         '已读取会话但无事件' if row['selected'] else '无新消息')
                    phase = 'ingest'
                    if hasattr(cursor, 'live_inbound'):
                        # Newly discovered history follows the ordinary first-notice path.
                        known = {r['message_id'] for r in self.store.list_replies() if r['platform'] == 'boss'}
                        cursor.known_inbound = {c: m for c, m in cursor.live_inbound.items()
                                               if f'{c}:{m}' in known}
                    row['added'] = ingest(self.store, source.platform, events, cursor=cursor)
                    row['ingested_events'] = row['added']
                    result['added'] += row['added']
                    phase = 'classify'
                    from job_agent.service.reply_classification import classify_pending
                    row['classification'] = classify_pending(self.store,self.config,model_limit=model_budget,platform=source.platform)
                    model_budget-=row['classification']['model_calls']
                    if source.platform == 'boss' and hasattr(cursor, 'live_inbound'):
                        from job_agent.monitor.overdue import remind
                        phase = 'overdue'
                        sent, failed = remind(self.store, self.config, cursor)
                        result['sent'] += sent
                        result['failed'] += failed
                        if not failed:
                            self.state.setdefault('boss', {})['scan_day'] = day
                    if self.config.tailor.enabled and self.config.tailor.trigger_on_resume_request:
                        from job_agent.service.tailor import resume_requests
                        row['tailor'] = resume_requests(self.store, self.config, platform=source.platform)
                except SpaceUnavailable as error:
                    diagnostic=report_error(error,platform=source.platform,stage=phase,alert=False)
                    self.state.setdefault(source.platform,{})['error_message']=diagnostic['error_message']
                    row.update(failure(error))
                    row['status'] = 'space_unavailable'
                    self.stopped = True
                    self._failure('space', 'space', **failure(error))
                    result['failed'] += 1
                    break
                except Exception as error:
                    if phase == 'rate_limit' and isinstance(error, RateDeferred) and error.code == 'cooldown':
                        # A passive monitor must yield its platform lock to owner actions.
                        # No fetch occurred: do not postpone the normal scheduled retry.
                        row.update(status='cooldown', retry_at=error.retry_at)
                        state = self.state.setdefault(source.platform, {})
                        if previous_poll is None:
                            state.pop('last_poll_at', None)
                        else:
                            state['last_poll_at'] = previous_poll
                        self._save()
                        result['skipped'] += 1
                        continue
                    diagnostic=report_error(error,platform=source.platform,stage=phase,alert=False)
                    self.state.setdefault(source.platform,{})['error_message']=diagnostic['error_message']
                    code = getattr(error, 'code', '')
                    if code in {'risk_control','unexpected_redirect'} and self.safety is not None:
                        self.safety.repo.pause(source.platform,code)
                        # Monitor owns the detailed, persisted per-reason alert.
                    if code in {'risk_control','unexpected_redirect'}:
                        if source.platform not in self.store.paused_platforms(): self.store.pause_platform(source.platform)
                        shared_pauses.update(self.store.paused_platforms())
                    kind = 'risk' if code in {'risk_control','unexpected_redirect'} else 'login' if code in {'not_logged_in', 'login_required', 'login_expired', 'auth_required'} else 'fetch'
                    row['status'] = 'risk_control_paused' if code in {'risk_control','unexpected_redirect'} else code or type(error).__name__
                    if kind == 'login':
                        self.paused.add(source.platform)
                        self.login_retry_at[source.platform] = time.time() + 1800
                    if not isinstance(error,RateDeferred) or phase == 'session_preflight':
                        detail = failure(error, stage=phase)
                        row.update(detail)
                        self._failure(source.platform, kind, **detail)
                    result['failed'] += 1
                else:
                    self._success(source.platform)
                finally:
                    ownership.__exit__(None,None,None)
                    if cursor is not None:row.update(cursor.stats())
                    row['dropped_or_unmatched']=max(row['raw_messages'],row['fetched_events'])-row['ingested_events']
                    self._diagnostics(source.platform, row)
                    logging.getLogger(__name__).info('platform=%s listed_conversations=%s fetched_events=%s ingested_events=%s dropped_or_unmatched=%s parse_failures=%s status=%s stage=%s reason_code=%s', source.platform, row['listed_conversations'], row['fetched_events'], row['ingested_events'], row['dropped_or_unmatched'], row['parse_failures'], row['status'], row.get('stage', 'complete'), row.get('reason_code', 'ok'))
            from job_agent.service.deliver import drain_notifications
            drain_notifications(self.store, self.config)
            notifications = poll_replies(self.store, self.config,wait_for_classification=True)
            for key in ('sent', 'failed', 'skipped'):
                result[key] += notifications[key]
            result['suppressed'] = notifications.get('suppressed', 0)
            return result
        finally:
            os.close(fd)
