"""Read-only authentication projection, with no cookies, IDs or account names."""
import logging
import json
import time
from dataclasses import asdict, dataclass
from job_agent.browser.base import BrowserError, SpaceUnavailable

from job_agent.platforms.spec import SPECS, spec_for

URLS = {name: spec.session_url for name, spec in SPECS.items()}
HOSTS = {name: set(spec.session_hosts) for name, spec in SPECS.items()}

# Known signed-in UI/state only; absence of a login modal is never evidence of login.
SESSION_JS=r'''(async () => { /* session.preflight */
 const read=()=>{
  const visible=e=>!!e && !!e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
  const text=document.body?.innerText||'';
  const challenges=[...document.querySelectorAll('[role=dialog],[role=alert],.geetest_panel,.nc-container,[class*=captcha],iframe[src*=captcha],.verify-wrap')].filter(visible);
  const login=/passport|login|signin/.test(location.hostname+location.pathname) || [...document.querySelectorAll('input[type=password],.login-dialog,.sign-form')].some(visible)
    || challenges.some(e=>/登录|登入|手机|密码/.test(e.innerText)&&/验证码|登录|密码/.test(e.innerText));
  const risk=challenges.some(e=>e.matches('.geetest_panel,.nc-container,[class*=captcha],iframe[src*=captcha],.verify-wrap')
    || /安全验证|人机验证|滑块|点选|行为验证|访问受限|操作频繁|请求过于频繁|账号异常/.test(e.innerText)
    || (!login&&/验证码/.test(e.innerText))) || /\/verify|captcha/.test(location.pathname);
  const platform=PLATFORM;
  let logged_in=false,account_type='unknown';
  SESSION_PROJECTION
  return {logged_in:logged_in&&!login,login,risk,account_type,expected_host:HOSTS.includes(location.hostname),loading:document.readyState!=='complete'||text.trim().length<30};
 };
 let d;
 for(let i=0;i<48;i++) {d=read();if(d.risk||d.login||(d.logged_in&&(PLATFORM!=='liepin'||d.account_type!=='unknown')))return d;await new Promise(r=>setTimeout(r,250));}
 return d;
})()'''


@dataclass(frozen=True)
class SessionResult:
    platform: str
    ok: bool
    reason: str
    logged_in: bool = False
    account_type: str = 'unknown'

    def as_dict(self):
        if self.ok:
            return asdict(self)
        from job_agent.runtime_policy import describe
        return {**asdict(self), 'reason_info': describe(self.reason, stage='session_preflight', platform=self.platform).as_dict()}


def check_session(browser,platform,space_name='job-agent 采集',expected_account_type='any'):
    spec = spec_for(platform)
    page=None
    try:
        page=browser.space(space_name).new_page()
        page.goto(spec.session_url,wait_ms=15000)
        script=SESSION_JS.replace('PLATFORM',json.dumps(platform)).replace('HOSTS',json.dumps(sorted(spec.session_hosts))).replace('SESSION_PROJECTION',spec.session_projection)
        for attempt in range(3):
            try:
                data=page.evaluate(script)
                break
            except BrowserError as exc:
                if exc.code != 'browser_evaluate_page_operation' or attempt == 2:
                    raise
                time.sleep(1.0)
        if not isinstance(data,dict):
            return SessionResult(platform,False,'session_unknown')
        logged=data.get('logged_in') is True
        account=data.get('account_type') if data.get('account_type') in {'student','professional'} else 'unknown'
        reason=('risk_control' if data.get('risk') else 'login_required' if data.get('login')
                else 'page_timeout' if not logged and data.get('loading') is True
                else 'login_required' if not logged
                else 'unexpected_redirect' if data.get('expected_host') is not True
                else 'account_type' if expected_account_type!='any' and account!=expected_account_type else '')
        logging.getLogger(__name__).info('session platform=%s logged_in=%s account_type=%s expected=%s reason=%s', platform,logged,account,expected_account_type,reason)
        return SessionResult(platform,not reason,reason,logged,account)
    except SpaceUnavailable:
        raise
    except Exception as exc:
        from job_agent.collect.deadline import CollectionTimeout
        if isinstance(exc,CollectionTimeout):raise
        from job_agent.runtime_policy import describe
        code = getattr(exc, 'code', '')
        return SessionResult(platform, False, describe(code).code if isinstance(exc, BrowserError) else 'session_unknown')
    finally:
        if page is not None:
            page.close()
