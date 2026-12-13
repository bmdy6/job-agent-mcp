"""Pure reason metadata. No I/O, exception bodies, status or receipt rewriting.

Metadata is advice, never authorization to send. Existing approvals, locks and
per-domain recovery rules still apply. Unrecognized codes fail closed.
"""
from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
import hashlib
import re


@dataclass(frozen=True)
class ReasonInfo:
    code: str
    stage: str
    platform: str
    category: str
    description: str
    owner: str
    owner_action: str
    effect: str = 'not_established'
    known: bool = True
    allow_automatic_effects: bool = False
    alert: bool = True
    blocks_collection: bool = True

    def as_dict(self):
        return asdict(self)


# Patterns are limited to namespaces already emitted by browser/monitor adapters.
# Values are descriptions and actions, never copied exception or platform text.
_GROUPS = (
    ('expected', 'scheduler', '等待既有条件或下个窗口；保留配额、频率和去重保护', {
        '': '无失败原因', 'job_closed': '岗位已关闭', 'job_unavailable': '岗位不可用',
        'cooldown': '间隔等待', 'daily_limit': '每日额度耗尽', 'hourly_limit': '小时额度耗尽',
        'outside_hours': '不在允许时段', 'disabled': '功能未启用', 'already_applied': '原站已申请',
        'fit_blocked': '岗位不符合当前筛选条件',
        'followup_ineligible': '不符合跟进条件', 'platform_busy': '平台锁被占用',
        'not_due': '尚未到执行时间', 'already_running': '任务已运行',
        'budget_exhausted': '本轮预算用尽', 'collection_timeout': '采集截止，已保存岗位保留',
        'not_started': '适配器确认没有开始动作', 'freshness_unknown': '岗位新鲜度未知',
        'agency_identity_unverified': '猎头/代招双身份尚未核验',
        'legacy_filtered': '旧版预筛记录', 'duplicate_company': '重复公司',
        'company_duplicate': '重复公司', 'terminated': '运行收到终止信号', 'stopped': '运行主动停止',
        'platform_paused': '持久平台暂停', 'ops_deep_suspended': '运维深度处理暂停',
        'automation_paused': '自动化已暂停', 'automation_only_reply': '仅监听模式',
    }),
    ('user_required', 'user', '保持暂停，等待本人在官方端确认；不得绕过账号保护', {
        'login_required': '需要本人登录', 'not_logged_in': '未登录', 'login_expired': '登录失效',
        'auth_required': '需要身份验证', 'login_paused': '登录暂停', 'risk_control': '风控停止',
        'risk_control_paused': '风控暂停', 'unexpected_redirect': '非预期域名跳转',
        'account_type': '账号类型不符合配置',
    }),
    ('actionable', 'auto-ops', '检查该阶段连接、代码与安全日志，离线修复；不要重放外部动作', {
        'config_error': '配置无效', 'receipt_unknown': '最终回执未知', 'page_structure': '页面结构未确认',
        'unexpected_error': '未分类执行错误', 'summary_*': '会话摘要未确认',
        'contacts_*': '联系人投影未确认', 'precheck_error': '效果前预检异常',
        'effect_error': '效果后异常', 'interrupted': '效果边界中断',
        'task_space': '任务空间无法核验', 'space_unavailable': '空间不可用或已被接管',
        'not_implemented': '能力未实现', 'session_unknown': '会话状态无法确认',
        'attachment': '精确附件无法核验', 'resume_flow_unverified': '简历流程未验证',
        'resume_attachment_required': '需要显式简历附件配置',
        'browser_error': '浏览器错误', 'browser_*': '浏览器操作失败', 'page_timeout': '页面操作超时',
        'connection_timeout': '浏览器连接超时', 'connection_error': '浏览器连接失败',
        'ego_startup_failed': '浏览器启动失败', 'ego_cli_unavailable': 'Ego CLI 不可执行',
        'ego_connection_error': 'Ego 连接失败',
        'application_confirmed_greeting_unknown': '申请已确认，招呼语回执未知',
        'application_confirmed_attachment_unknown': '申请已确认，附件回执未知',
    }),
)
NON_ALERT_CODES = frozenset({'collection_timeout', 'daily_limit', 'not_started', 'agency_identity_unverified', 'terminated'})
NON_BLOCKING_COLLECTION_ERRORS = frozenset({'collection_timeout', 'daily_limit', 'hourly_limit'})


# The driver emits finite operation/step names; namespace matches alone cannot
# establish that a code is understood well enough to resume effects.
_BROWSER_METHODS = ('space keepalive new_page tabs shutdown ready click hover fill click_projected '
                    'read_detail goto keyboard_press evaluate snapshot url waitForSelector waitForURL close screenshot unknown').split()
_BROWSER_STEPS = ('connection resolve selector_wait target_geometry mouse_move target_recheck '
                  'mouse_down mouse_up post_click_observation keyboard_input page_operation unknown').split()
_DYNAMIC_CODES = {f'browser_{method}_{step}' for method in _BROWSER_METHODS for step in _BROWSER_STEPS}
_DYNAMIC_CODES |= {'summary_unconfirmed', 'contacts_unconfirmed', 'summary_field_invalid', 'contacts_unreadable'}
_DYNAMIC_CODES |= {'summary_field_missing:' + field for field in ('latestMsgId', 'unReadCnt', 'id')}


def patterns(category):
    # Legacy login aliases have metadata but must not expand default topic routing.
    aliases = {'not_logged_in', 'login_expired', 'auth_required'}
    return [code for group, _, _, codes in _GROUPS if group == category for code in codes if code not in aliases]


def _safe(value, fallback):
    return value if isinstance(value, str) and re.fullmatch(r'[a-z][a-zA-Z0-9_]{0,99}(?::(?:latestMsgId|unReadCnt|id))?', value) else fallback


def describe(code, *, stage='unknown', platform='all', effect=None):
    """Resolve static guidance; unsafe unknown input gets a traceable digest.

    The caller may supply the observed effect boundary; a reason alone never
    proves that no external action occurred (including browser connection errors).
    """
    code = getattr(code, 'value', code)
    safe = '' if code == '' else _safe(code, 'unknown_' + hashlib.sha256(str(code).encode()).hexdigest()[:16])
    stage = _safe(stage, 'unknown')
    platform = platform if platform in {'all', 'boss', 'zhilian', 'liepin', '51job', 'nowcoder', 'maimai'} else 'unknown'
    for category, owner, action, codes in _GROUPS:
        for pattern, description in codes.items():
            if fnmatchcase(safe, pattern):
                known = '*' not in pattern or safe in _DYNAMIC_CODES
                inferred = ('partial' if safe.startswith('application_confirmed_') else
                            'unknown' if safe in {'receipt_unknown', 'interrupted', 'effect_error'} else 'not_established')
                return ReasonInfo(safe, stage, platform, category, description,
                    owner if known else 'codex-deep',
                    action if known else '停止自动副作用，按原码和阶段诊断；不要重投',
                    effect if known and effect in {'none', 'unknown', 'partial', 'confirmed'} else inferred if known else 'unknown',
                    known=known,
                    alert=safe not in NON_ALERT_CODES,
                    blocks_collection=safe not in NON_BLOCKING_COLLECTION_ERRORS)
    return ReasonInfo(safe, stage, platform, 'unknown', '未知原因码；未证明可安全重试',
                      'codex-deep', '停止自动副作用，按原码、阶段和运行编号诊断；不要重投',
                      effect='unknown', known=False)
