"""Plain-language operator actions and shared account-incident identities."""
from contextlib import nullcontext
from datetime import datetime
from hashlib import sha256
import logging
import sqlite3
import time
from zoneinfo import ZoneInfo

from job_agent.platforms.spec import PLATFORM_LABELS
from job_agent.textfmt import clip


_ACTIONS = {
    'login_required': ('需要登录', '在 Ego 空间「{space}」登录该平台，完成原站要求的扫码或验证。'),
    'account_type': ('当前账号身份不符合配置', '在 Ego 空间「{space}」切换到配置要求的账号身份（例如社招或校招）。'),
    'risk_control': ('原站触发风控或验证', '本人到官方端确认账号状态并按提示完成验证，确认恢复后再手动解除平台暂停。'),
    'unexpected_redirect': ('原站跳转到了异常页面', '本人打开官方入口，确认账号和页面正常后再手动解除平台暂停。'),
}
_ALIASES = {
    'login_paused': 'login_required', 'login_expired': 'login_required',
    'not_logged_in': 'login_required', 'auth_required': 'login_required',
    'risk_control_paused': 'risk_control',
}
SESSION_REASONS = ('login_required', 'account_type')
PAUSE_REASONS = ('risk_control', 'unexpected_redirect')


def account_reason(platform, reason):
    canonical = _ALIASES.get(reason, reason)
    return canonical if platform in PLATFORM_LABELS and canonical in _ACTIONS else None


def _space_id(space):
    return sha256(space.encode()).hexdigest()[:24]


def _scope(incident, space):
    # Unscoped reports (including the ops self-check) share the first known
    # space's receipt. Every other space owns its own recovery lifecycle.
    return space if space and incident.get('primary') not in (None, space) else 'base'


def _key_prefix(platform, reason, scope, recovered):
    return f'platform-action:{platform}:{reason}:{scope}:{int(recovered*1e6)}'


def account_action(config, store, platform, reason, *, impact, space=None, at=None):
    """Register a fault and return the current scope's notification key and copy."""
    canonical = account_reason(platform, reason)
    if not canonical:
        return None
    observed = time.time() if at is None else at
    space_id = _space_id(space) if space and canonical in SESSION_REASONS else None
    kind = f'ops_account_recovery:{platform}'
    with (nullcontext() if store.connection.in_transaction else store.transaction()):
        state = store.latest_run(kind) or {}
        incident = state.setdefault(canonical, {})
        scope = _scope(incident, space_id)
        lifecycle = incident.setdefault('scopes', {}).setdefault(scope, {})
        recovered = lifecycle.get('recovered_at', 0)
        if observed <= recovered:
            return None
        bind_primary = space_id and 'primary' not in incident
        if bind_primary:
            incident['primary'] = space_id
        if bind_primary or not lifecycle.get('active'):
            lifecycle['active'] = True
            store.save_run(kind, state)

    day = datetime.fromtimestamp(observed, ZoneInfo(config.engine.timezone)).date()
    label = PLATFORM_LABELS[platform]
    problem, next_step = _ACTIONS[canonical]
    space_label = clip(space or config.collect.task_space_name, 80)
    scope_line = f'新增受影响空间：{space_label}\n' if scope != 'base' else ''
    return (f'{_key_prefix(platform, canonical, scope, recovered)}:{day}',
            f'需要你处理｜{label}：{problem}',
            f'平台：{label}\n{scope_line}影响：{impact}\n'
            f'你要做：{next_step.format(space=space_label)}\n原因码：{reason}')


def current_account_action(store, key):
    """Check an outbox key while holding the notification sender lock."""
    if not key or not key.startswith('platform-action:'):
        return True
    _, platform, reason, scope, generation, _ = key.split(':')
    state = store.latest_run(f'ops_account_recovery:{platform}') or {}
    lifecycle = state.get(reason, {}).get('scopes', {}).get(scope, {})
    return lifecycle.get('active', False) and generation == str(int(lifecycle.get('recovered_at', 0)*1e6))


def rearm_account_actions(store, platform, reasons, *, space=None):
    """Retire only the verified scope, even while notification delivery is disabled."""
    if platform not in PLATFORM_LABELS:
        return
    from job_agent.notify import SEND_BUDGET_SECONDS
    from job_agent.store.notifications import notification_sender
    kind = f'ops_account_recovery:{platform}'
    space_id = _space_id(space) if space else None
    try:
        state = store.latest_run(kind) or {}
        if not _active_scopes(state, reasons, space_id):
            return
        with notification_sender(time.monotonic()+SEND_BUDGET_SECONDS+5, store), store.transaction():
            state = store.latest_run(kind) or {}
            affected = _active_scopes(state, reasons, space_id)
            for reason, scope, lifecycle in affected:
                key = _key_prefix(platform, reason, scope, lifecycle.get('recovered_at', 0))
                store.connection.execute(
                    """UPDATE notifications SET status='sent',error='account_action_recovered',next_retry_at=NULL
                       WHERE status<>'sent' AND (dedupe_key GLOB ? OR dedupe_key GLOB ?)""",
                    (f'user:{key}:*', f'ops:user:{key}:*'))
                lifecycle.update(active=False, recovered_at=time.time())
            if affected:
                store.save_run(kind, state)
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning('account action recovery unavailable platform=%s', platform)


def _active_scopes(state, reasons, space):
    affected = []
    for reason in reasons:
        incident = state.get(reason, {})
        scope = _scope(incident, space if reason in SESSION_REASONS else None)
        lifecycle = incident.get('scopes', {}).get(scope, {})
        if lifecycle.get('active'):
            affected.append((reason, scope, lifecycle))
    return affected
