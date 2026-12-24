"""Declarative platform capability & policy contract.

Core layers (engine, service, store, monitor, collect) should read capabilities
from this table instead of scattering `if platform == '...'` checks.
"""
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class PlatformSpec:
    name: str
    label: str
    module_dir: str
    action_id: str = 'apply_resume'
    supports_followup: bool = False
    preflight_attachment: bool = True
    supports_application_receipt: bool = False
    supports_readonly_requeue: bool = False
    resume_flow_verified: bool = True
    requires_attachment_for_resume: bool = False
    safe_daily_cap: int | None = None
    summary_note: str = ''
    collection_requires_login: bool = True
    # Only trusted built-in declarations select code, never user configuration.
    tool_order: int = 0
    adapter_class: str = ''
    reply_source: bool = True
    session_url: str = ''
    session_hosts: tuple[str, ...] = ()
    chat_hosts: tuple[str, ...] = ()
    job_hosts: tuple[str, ...] = ()
    session_projection: str = ''
    greeting_newline: str = 'reject'
    greeting_paragraphs: bool = False
    delivery_maturity: Literal['verified', 'experimental', 'blocked'] = 'blocked'


SPECS: dict[str, PlatformSpec] = {
    'boss': PlatformSpec(
        name='boss',
        delivery_maturity='verified',
        tool_order=0,
        adapter_class='BossAdapter',
        session_url='https://www.zhipin.com/web/geek/resume',
        session_hosts=('www.zhipin.com',),
        session_projection=r'''logged_in=[...document.querySelectorAll('.nav-figure,.user-name')].some(e=>visible(e)&&!!e.textContent.trim()) || /退出登录/.test(text);''',
        greeting_newline='shift_enter',
        greeting_paragraphs=True,
        label='BOSS',
        module_dir='boss',
        action_id='greeting',
        supports_followup=True,
        safe_daily_cap=150,
    ),
    'zhilian': PlatformSpec(
        name='zhilian',
        delivery_maturity='verified',
        tool_order=3,
        adapter_class='ZhilianAdapter',
        session_url='https://i.zhaopin.com/im',
        session_hosts=('i.zhaopin.com',),
        session_projection=r'''logged_in=[...document.querySelectorAll('.user-name,.userName,.user__name,.zp-user-name,.user-info__name,.c-login__top__name')].some(e=>visible(e)&&!!e.textContent.trim()&&!/登录|注册/.test(e.textContent)) || /退出登录|退出账号/.test(text);''',
        greeting_paragraphs=True,
        label='智联',
        module_dir='zhilian',
        supports_application_receipt=True,
        supports_readonly_requeue=True,
        safe_daily_cap=100,
    ),
    'liepin': PlatformSpec(
        name='liepin',
        tool_order=1,
        adapter_class='LiepinAdapter',
        session_url='https://c.liepin.com/',
        session_hosts=('c.liepin.com',),
        job_hosts=('www.liepin.com', 'wow.liepin.com'),
        session_projection=r''' {
    logged_in=[...document.querySelectorAll('.header-quick-menu-username')].some(visible) || /退出登录/.test(text);
    // Switch labels refer to the destination account type, never the current one.
    if([...document.querySelectorAll('[class^=student-v]')].some(e=>/当前为学生版/.test(e.textContent)))account_type='student';
    else if(/切换.{0,3}(职场版|社会招聘)|我是职场人/.test(text))account_type='student';
    else if(/切换.{0,3}(学生版|校园版)|我是学生/.test(text))account_type='professional';
    else if(/学生版|校园版/.test(text))account_type='student';
    else if(/职场版/.test(text))account_type='professional';
  }''',
        delivery_maturity='blocked',
        label='猎聘',
        module_dir='liepin',
        resume_flow_verified=False,
    ),
    '51job': PlatformSpec(
        name='51job',
        delivery_maturity='verified',
        tool_order=2,
        adapter_class='Job51Adapter',
        session_url='https://www.51job.com/resume/center',
        session_hosts=('www.51job.com', 'we.51job.com'),
        chat_hosts=('i.51job.com', 'www.51job.com', 'we.51job.com'),
        job_hosts=('jobs.51job.com',),
        session_projection=r'''logged_in=!!document.querySelector('#app')?.__vue__?.$store?.state?.commonStore?.accountId || /退出登录/.test(text);''',
        label='51job',
        module_dir='job51',
        preflight_attachment=False,
        requires_attachment_for_resume=True,
        summary_note='51job：成功表示申请后指定附件回执已确认；桌面流程未发送招呼语，已申请和招呼语送达分别统计。',
    ),
    'nowcoder': PlatformSpec(
        name='nowcoder',
        tool_order=4,
        adapter_class='NowcoderAdapter',
        session_url='https://www.nowcoder.com/jobs/school/jobs',
        session_hosts=('www.nowcoder.com',),
        session_projection=r'''logged_in=!!document.querySelector('.js-nowcoder-header')?.__vue__?.userInfo?.isLogin;''',
        delivery_maturity='verified',
        summary_note='牛客：成功表示正式投递回执已确认；牛客无招呼语。',
        label='牛客',
        module_dir='nowcoder',
    ),
    'maimai': PlatformSpec(
        name='maimai',
        tool_order=5,
        adapter_class='MaimaiAdapter',
        session_url='https://maimai.cn/n/platform/homepage',
        session_hosts=('maimai.cn',),
        session_projection=r'''logged_in=!![...document.querySelectorAll('button[aria-label^="账号菜单："]')].find(visible);''',
        delivery_maturity='experimental',
        label='脉脉',
        module_dir='maimai',
        collection_requires_login=False,  # Anonymous public directory, never App messages.
        resume_flow_verified=False,  # Public website only provides an App handoff.
    ),
}

PLATFORM_LABELS: dict[str, str] = {name: spec.label for name, spec in SPECS.items()}
SAFE_DAILY_CAPS: dict[str, int] = {
    name: spec.safe_daily_cap for name, spec in SPECS.items() if spec.safe_daily_cap is not None
}


def spec_for(platform: str) -> PlatformSpec:
    if platform not in SPECS:
        raise ValueError(f'Unknown platform: {platform}')
    return SPECS[platform]


def is_trusted_chat_url(platform: str, url: str) -> bool:
    """Validate that a stored chat link belongs to the platform's trusted HTTPS host."""
    if not url or not isinstance(url, str) or len(url) > 512 or any(ch.isspace() for ch in url):
        return False
    spec = SPECS.get(platform)
    if spec is None:
        return False
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    allowed_hosts = spec.chat_hosts or spec.session_hosts
    if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.fragment:
        return False
    return (parsed.hostname or '').lower() in allowed_hosts


# Compatibility exports: one identity list, preserving historical tool enum order.
PLATFORMS = tuple(SPECS)
Platform = Literal[PLATFORMS]
ToolPlatform = Literal[tuple(sorted(SPECS, key=lambda name: SPECS[name].tool_order))]
