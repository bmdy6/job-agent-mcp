"""Session skips, durable risk pause, and explicit login-guarded resume."""
import logging
import sqlite3
from job_agent.platforms.session import check_session
from job_agent.engine.rate import RateDeferred
from job_agent.store.automation import AutomationRepository

from job_agent.platforms.spec import PLATFORM_LABELS as LABELS
from job_agent.user_action import (
    PAUSE_REASONS, SESSION_REASONS, account_action, account_reason, rearm_account_actions,
)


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
        self.alert(platform,'risk_control')

    def resume(self,platform):
        # Explicit command only. Successful periodic preflight never clears a pause.
        original=self.repo.pause_token(platform)
        result=self.inspect(platform)
        if not result.ok:
            return {'resumed':False,**result.as_dict()}
        resumed=self.repo.resume(platform,expected=original)
        if resumed:
            rearm_account_actions(self.repo.store, platform, PAUSE_REASONS)
        return {**result.as_dict(),'resumed':resumed,**({'reason':'pause_changed'} if not resumed else {})}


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
