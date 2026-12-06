"""Session skips, durable risk pause, and login-guarded recovery."""
import logging
import sqlite3
import math
import time
from datetime import datetime
from job_agent.platforms.session import check_session
from job_agent.engine.rate import RateDeferred
from job_agent.store.automation import AutomationRepository

from job_agent.platforms.spec import PLATFORM_LABELS as LABELS
from job_agent.user_action import (
    PAUSE_REASONS, SESSION_REASONS, account_action, account_reason, rearm_account_actions,
)

AUTO_RESUME_REASONS = frozenset({'risk_control', 'unexpected_redirect', 'login_required'})
AUTO_RESUME_BACKOFF_SECONDS = (7200, 14400, 28800, 86400)


def pause_probe_due(pause_token, probe_state, now_ts):
    """Fail closed on malformed timestamps/state; no browser or persistence effects."""
    if not pause_token or pause_token[0] not in AUTO_RESUME_REASONS:
        return False
    paused_at = pause_token[1]
    try:
        paused_at_ts = datetime.fromisoformat(paused_at.replace('Z', '+00:00')).timestamp()
        next_probe_at = paused_at_ts + (1800 if pause_token[0] == 'login_required' else AUTO_RESUME_BACKOFF_SECONDS[0])
        if probe_state.get('paused_at') == paused_at:
            next_probe_at = float(probe_state.get('next_probe_at', next_probe_at))
        return math.isfinite(next_probe_at) and now_ts >= next_probe_at
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return False


def telegram_alert(config,platform,reason,space_name=None):
    if not config.notify.enabled:
        return
    from job_agent.observability import notify_once
    canonical = account_reason(platform, reason)
    space = space_name or config.collect.task_space_name
    telegram_ok = True
    types = {channel.type for channel in config.notify.channels.values() if channel.enabled}
    if canonical and 'telegram' in types:
        from job_agent.store import Store
        impact = '该平台的自动操作已暂停。' if canonical in PAUSE_REASONS else '本轮需要该账号的自动操作已跳过。'
        try:
            with Store() as store:
                action = account_action(config, store, platform, reason, space=space, impact=impact)
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning('account alert registration unavailable platform=%s', platform)
            telegram_ok = False
        else:
            if action:
                key, title, text = action
                telegram_ok = notify_once(config, key, title, text, platform=platform, daily=True,
                                          topic='user_action', channel_type='telegram')
    if canonical and 'webhook' not in types:
        return telegram_ok

    from job_agent.textfmt import kv
    from job_agent.runtime_policy import describe
    info = describe(reason, stage='session_preflight', platform=platform)
    action = info.owner_action
    if reason in {'login_required', 'login_paused', 'not_logged_in', 'login_expired', 'auth_required'}:
        action = f'在 Ego 空间「{space}」登录'
    elif reason == 'ego_cli_unavailable':
        action = '检查 Ego CLI 可执行路径和权限。'
    elif reason in {'ego_connection_error', 'ego_startup_failed', 'browser_error', 'page_timeout'}:
        action = '检查 Ego Lite 是否可启动、连接及任务空间状态，再重试检查。'
    text=kv([('平台',LABELS[platform]),('原因码',info.code),('问题',info.description),('处理',action)])
    from job_agent.monitor.receipts import digest
    key='platform-error:'+digest(platform,reason,space)
    legacy_ok = notify_once(config,key,'job-agent 平台检查',text,
                            platform=platform,channel_type='webhook' if canonical else None)
    return telegram_ok and legacy_ok


class PlatformSafety:
    def __init__(self,browser,store,config,*,check=check_session,alert=None,space_name=None):
        # Each engine checks login in the Ego space it already owns; cookies are profile-wide.
        self.space_name=space_name or config.collect.task_space_name
        self.browser,self.repo,self.config,self.check=browser,AutomationRepository(store),config,check
        self.checked=False
        self.alert_failed=set()
        self.alert=alert or (lambda p,c:telegram_alert(config,p,c,self.space_name))

    def inspect(self,platform):
        self.checked=True
        expected=self.config.engine.platforms[platform].expected_account_type
        result=self.check(self.browser,platform,self.space_name, **({'expected_account_type':expected} if expected!='any' else {}))
        if result.reason in {'risk_control','unexpected_redirect'}:
            self.repo.pause(platform,result.reason)
        if not result.ok:
            try:
                if self.alert(platform,result.reason) is False:
                    self.alert_failed.add(platform)
                else:
                    self.alert_failed.discard(platform)
            except Exception:
                self.alert_failed.add(platform)
                logging.getLogger(__name__).error('platform alert failed platform=%s reason=%s',platform,result.reason)
        else:
            from job_agent.observability import recover_alerts
            recover_alerts(self.config,platform)
            rearm_account_actions(self.repo.store, platform, SESSION_REASONS, space=self.space_name)
            self.alert_failed.discard(platform)
        return result

    def require(self,platform):
        if platform in self.repo.pauses():
            raise RateDeferred('risk_control')
        result=self.inspect(platform)
        if not result.ok:
            error=RateDeferred(result.reason)
            error.alert_failed=platform in self.alert_failed
            raise error
        return result

    def pause(self,platform):
        self.repo.pause(platform)
        self.repo.set_state(platform, 'pause_probe', {})
        self.alert(platform,'risk_control')

    def resume(self,platform):
        # A successful preflight alone never clears a pause; recovery uses CAS.
        original=self.repo.pause_token(platform)
        result=self.inspect(platform)
        if not result.ok:
            return {'resumed':False,**result.as_dict()}
        resumed=self.repo.resume(platform,expected=original)
        if resumed:
            self.repo.set_state(platform, 'pause_probe', {})
            rearm_account_actions(self.repo.store, platform, PAUSE_REASONS)
        return {**result.as_dict(),'resumed':resumed,**({'reason':'pause_changed'} if not resumed else {})}

    def try_auto_resume(self, platform, *, now_ts=None):
        now_ts = time.time() if now_ts is None else now_ts
        original = self.repo.pause_token(platform)
        state = self.repo.state(platform, 'pause_probe')
        if not pause_probe_due(original, state, now_ts):
            return {'platform': platform, 'resumed': False, 'probed': False, 'reason': 'cooldown_active'}
        attempts = 0
        if state.get('paused_at') == original[1]:
            attempts = max(0, int(state.get('attempts', 0)))
        res = self.resume(platform)
        if res['resumed']:
            logging.getLogger(__name__).info(
                'platform auto-resumed after cooldown platform=%s attempts=%s', platform, attempts)
            return {**res, 'probed': True, 'auto': True}
        attempts += 1
        backoff = AUTO_RESUME_BACKOFF_SECONDS[min(attempts, len(AUTO_RESUME_BACKOFF_SECONDS) - 1)]
        if res.get('reason') == 'login_required':
            backoff = min(backoff, 1800)
        # inspect() refreshes a blocked pause. Bind backoff to that new token,
        # but never attach it to a concurrent pause that defeated the resume CAS.
        current = self.repo.pause_token(platform)
        if current and res.get('reason') != 'pause_changed':
            self.repo.set_state(platform, 'pause_probe', {
                'paused_at': current[1], 'attempts': attempts, 'last_probe_at': now_ts,
                'next_probe_at': now_ts + backoff})
        logging.getLogger(__name__).info(
            'platform auto-resume deferred platform=%s reason=%s next_probe_in=%ss',
            platform, res.get('reason'), backoff)
        return {**res, 'probed': True, 'auto': True, 'next_probe_at': now_ts + backoff}


def try_auto_resume_paused_platforms(store, config, *, now_ts=None, prober=None):
    from uuid import uuid4
    from job_agent.browser.ego import EgoBrowser
    from job_agent.browser.platform_lock import platform_lock

    now_ts = time.time() if now_ts is None else now_ts
    repo = AutomationRepository(store)
    enabled = {p for settings in (config.collect.platforms, config.engine.platforms)
               for p, setting in settings.items() if setting.enabled}
    results = {}
    for platform, reason in store.paused_platforms().items():
        if platform not in enabled or reason not in AUTO_RESUME_REASONS:
            continue
        try:
            if not pause_probe_due(repo.pause_token(platform), repo.state(platform, 'pause_probe'), now_ts):
                continue
            with platform_lock(platform):
                # Another owner may have recovered or extended the cooldown while we waited.
                if not pause_probe_due(repo.pause_token(platform), repo.state(platform, 'pause_probe'), now_ts):
                    continue
                if prober is not None:
                    res = prober(platform, now_ts)
                else:
                    space_name = f'job-agent recovery {platform} {uuid4().hex}'
                    browser = EgoBrowser(keepalive_seconds=0, human_input=config.browser.human_input)
                    try:
                        def recovery_check(browser, platform, stable_space, **kwargs):
                            return check_session(browser, platform, space_name, **kwargs)

                        res = PlatformSafety(browser, store, config, check=recovery_check).try_auto_resume(
                            platform, now_ts=now_ts)
                    finally:
                        browser.shutdown(space_name, finish=True)
                if res.get('probed'):
                    results[platform] = res
        except Exception:
            logging.getLogger(__name__).exception('platform auto-resume failed platform=%s', platform)
    return results


def resume_platform(platform):
    from uuid import uuid4
    from job_agent.browser.ego import EgoBrowser
    from job_agent.browser.platform_lock import platform_lock, PlatformBusy
    from job_agent.config import load_config
    from job_agent.store import Store
    try:
        with platform_lock(platform):
            with Store() as store:
                config=load_config()
                space_name=f'job-agent recovery {platform} {uuid4().hex}'
                browser=EgoBrowser(keepalive_seconds=0,human_input=config.browser.human_input)
                try:
                    def recovery_check(browser, platform, stable_space, **kwargs):
                        # Probe only our transient space; alerts/rearm retain the configured scope.
                        return check_session(browser, platform, space_name, **kwargs)

                    return PlatformSafety(browser,store,config,check=recovery_check).resume(platform)
                finally:
                    browser.shutdown(space_name,finish=True)
    except PlatformBusy:
        return {'platform':platform,'resumed':False,'reason':'platform_busy',
                'action':'Wait for platform automation to finish, then retry resume-platform.'}
