"""Session skips, durable risk pause, and explicit login-guarded resume."""
import logging
from job_agent.platforms.session import check_session
from job_agent.engine.rate import RateDeferred
from job_agent.store.automation import AutomationRepository

from job_agent.platforms.spec import PLATFORM_LABELS as LABELS


def telegram_alert(config,platform,reason,space_name=None):
    if not config.notify.enabled:
        return
    from job_agent.textfmt import kv
    from job_agent.runtime_policy import describe
    info = describe(reason, stage='session_preflight', platform=platform)
    action = info.owner_action
    if reason in {'login_required', 'login_paused', 'not_logged_in', 'login_expired', 'auth_required'}:
        action = f'在 Ego 空间「{space_name or config.collect.task_space_name}」登录'
    text=kv([('平台',LABELS[platform]),('原因码',info.code),('问题',info.description),('处理',action)])
    from job_agent.observability import notify_once
    from job_agent.monitor.receipts import digest
    key='platform-error:'+digest(platform,reason,space_name or config.collect.task_space_name)
    return notify_once(config,key,'job-agent 平台检查',text,
                       platform=platform)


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
        return {**result.as_dict(),'resumed':resumed,**({'reason':'pause_changed'} if not resumed else {})}


def resume_platform(platform):
    from job_agent.browser.ego import EgoBrowser
    from job_agent.config import load_config
    from job_agent.store import Store
    config=load_config()
    browser=EgoBrowser(keepalive_seconds=0,human_input=config.browser.human_input)
    try:
        with Store() as store:
            return PlatformSafety(browser,store,config).resume(platform)
    finally:
        browser.shutdown(config.collect.task_space_name)
