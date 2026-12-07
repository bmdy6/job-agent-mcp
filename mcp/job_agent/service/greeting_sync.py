"""Explicit account-default sync, preview first; never participates in daily delivery."""
from job_agent.config import load_config
from job_agent.platforms.greeting import prepare_greeting

def sync_default_greeting(platform, confirm=False):
    if type(confirm) is not bool: raise ValueError('confirm must be boolean')
    if platform == '51job':
        return {'platform': platform, 'supported': False, 'changed': False,
                'reason': '2026-11-30 桌面只读核查未找到默认招呼语设置；'
                          '已投递记录的立即沟通仅展示二维码，无网页消息编辑器与发送回执。'
                          '继续 greeting_mode: none；证据范围见 docs/greetings.md。'}
    if platform!='zhilian':
        return {'platform':platform,'supported':False,'changed':False,
                'reason':'未取得桌面默认招呼语编辑器与回读证据'}
    config=load_config()
    pcfg=config.engine.platforms[platform]
    if pcfg.greeting_mode!='platform_default': raise ValueError('Platform must use platform_default mode')
    from job_agent.platforms.salutation import prefix
    text=prepare_greeting(platform,prefix(pcfg.greeting, settings=config.greetings.salutation),pcfg.greeting_newline_separator, paragraph_separator=pcfg.greeting_paragraph_separator)
    from job_agent.browser.platform_lock import platform_lock
    from job_agent.browser.ego import EgoBrowser
    from job_agent.platforms.zhilian import default_greeting as site
    # Per-platform lock serializes with delivery; no config or job-database writes.
    with platform_lock(platform):
        browser=EgoBrowser(human_input=config.browser.human_input,keepalive_seconds=0)
        name='job-agent 默认招呼语同步'
        space=browser.space(name)
        page=space.new_page()
        try:
            page.goto(site.URL,wait_ms=15000)
            page.wait_for('.greeting-left-nav__item')
            page.click(site.NAV)
            page.wait_for('.greeting-list__item')
            return {'platform':platform,'supported':True,
                    **config.engine.greeting_selection(platform),
                    **site.synchronize(page,text,confirm)}
        finally:
            page.close()
            browser.shutdown(name)
