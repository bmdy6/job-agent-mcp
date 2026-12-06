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
_UNSCOPED = 'unknown'
_UNSCOPED_STEPS = {
    'login_required': '请在工作台查看受影响的任务，找到对应空间后登录该平台。',
    'account_type': '请在工作台查看受影响的任务，找到对应空间后切换到要求的账号身份。',
}


def account_reason(platform, reason):
    canonical = _ALIASES.get(reason, reason)
    return canonical if platform in PLATFORM_LABELS and canonical in _ACTIONS else None


def _space_id(space):
    return sha256(space.encode()).hexdigest()[:24]


def _key_prefix(platform, reason, scope, retired_at):
    return f'platform-action:{platform}:{reason}:{scope}:{int(retired_at*1e6)}'


def _retire_scope(store, platform, reason, scope, lifecycle, at, error):
    key = _key_prefix(platform, reason, scope, lifecycle.get('retired_at', 0))
    # Match the outbox's terminal receipt convention. sent_at remains NULL.
    store.connection.execute(
        """UPDATE notifications SET status='sent',error=?,next_retry_at=NULL
           WHERE status<>'sent' AND (dedupe_key GLOB ? OR dedupe_key GLOB ?)""",
        (error, f'user:{key}:*', f'ops:user:{key}:*'))
    lifecycle.update(active=False, retired_at=at)


def _sender_lock(store):
    # Network senders can write receipts. Always take their lock before
    # starting our own write transaction.
    from job_agent.notify import SEND_BUDGET_SECONDS
    from job_agent.store.notifications import notification_sender, notification_sender_held
    if store.connection.in_transaction and not notification_sender_held(store):
        raise RuntimeError('account action sender lock requires no open write transaction')
    return notification_sender(time.monotonic()+SEND_BUDGET_SECONDS+5, store)


def account_action(config, store, platform, reason, *, impact, space=None, at=None):
    """Register a fault and return the current scope's notification key and copy."""
    canonical = account_reason(platform, reason)
    if not canonical:
        return None
    observed = time.time() if at is None else at
    day = datetime.fromtimestamp(observed, ZoneInfo(config.engine.timezone)).date().isoformat()
    session = canonical in SESSION_REASONS
    scope = (_space_id(space) if space else _UNSCOPED) if session else 'base'
    kind = f'ops_account_recovery:{platform}'
    # A scheduled check may already own both locks, in the required order.
    # Join that transaction so its slot, lifecycle and outbox roll back together.
    with _sender_lock(store), (nullcontext() if store.connection.in_transaction else store.transaction()):
        state = store.latest_run(kind) or {}
        scopes = state.setdefault(canonical, {})
        known = [value for name, value in scopes.items() if name != _UNSCOPED]
        if scope == _UNSCOPED and any(value.get('active') or observed <= value.get('retired_at', 0)
                                      for value in known):
            return None
        lifecycle = scopes.setdefault(scope, {})
        retired_at = lifecycle.get('retired_at', 0)
        last_observed_at = lifecycle.get('observed_at', 0)
        if observed < last_observed_at or observed <= max(retired_at, lifecycle.get('verified_at', 0)):
            return None
        unknown = scopes.get(_UNSCOPED, {})
        if not lifecycle.get('active'):
            if session and space and unknown.get('active'):
                if observed < unknown.get('observed_at', 0):
                    return None
                _retire_scope(store, platform, canonical, _UNSCOPED, unknown,
                              observed, 'account_action_scope_confirmed')
        if observed > last_observed_at:
            lifecycle.update(active=True, observed_at=observed, observed_day=day)
            store.save_run(kind, state)

    label = PLATFORM_LABELS[platform]
    problem, next_step = _ACTIONS[canonical]
    scope_line = ''
    if scope == _UNSCOPED:
        scope_line = '具体 Ego 空间尚未确认。\n'
        next_step = _UNSCOPED_STEPS[canonical]
    elif session:
        space_label = clip(space, 80)
        if known and any(value is not lifecycle and value.get('active') for value in known):
            scope_line = f'新增受影响空间：{space_label}\n'
        next_step = next_step.format(space=space_label)
    return (f'{_key_prefix(platform, canonical, scope, retired_at)}:{day}',
            f'需要你处理｜{label}：{problem}',
            f'平台：{label}\n{scope_line}影响：{impact}\n'
            f'你要做：{next_step}\n原因码：{reason}')


def current_account_action(store, key):
    """Check an outbox key while holding the notification sender lock."""
    if not key or not key.startswith('platform-action:'):
        return True
    segments = key.split(':')
    if len(segments) != 6:
        return False
    _, platform, reason, scope, generation, day = segments
    state = store.latest_run(f'ops_account_recovery:{platform}') or {}
    lifecycle = state.get(reason, {}).get(scope, {})
    return (lifecycle.get('active', False)
            and generation == str(int(lifecycle.get('retired_at', 0)*1e6))
            and lifecycle.get('observed_day') == day)


def retire_account_entry(store, ident):
    """Close a suppressed entry without fabricating a transport attempt or receipt."""
    store.connection.execute(
        """UPDATE notifications SET status='sent',error='account_action_suppressed',next_retry_at=NULL
           WHERE id=? AND status<>'sent'""", (ident,))


def rearm_account_actions(store, platform, reasons, *, space=None):
    """Retire only the verified scope, even while notification delivery is disabled."""
    if platform not in PLATFORM_LABELS:
        return
    kind = f'ops_account_recovery:{platform}'
    space_id = _space_id(space) if space else None
    verified_at = time.time()
    try:
        with store.transaction():
            state = store.latest_run(kind) or {}
            if not _active_scopes(state, reasons, space_id, verified_at):
                if _record_verification(state, reasons, space_id, verified_at):
                    store.save_run(kind, state)
                return
        with _sender_lock(store), store.transaction():
            state = store.latest_run(kind) or {}
            affected = _active_scopes(state, reasons, space_id, verified_at)
            for reason, scope, lifecycle in affected:
                _retire_scope(store, platform, reason, scope, lifecycle, verified_at, 'account_action_recovered')
            if _record_verification(state, reasons, space_id, verified_at) or affected:
                store.save_run(kind, state)
    except (OSError, RuntimeError, sqlite3.Error):
        logging.getLogger(__name__).warning('account action recovery unavailable platform=%s', platform)


def _record_verification(state, reasons, space, verified_at):
    changed = False
    for reason in reasons:
        scope = space if reason in SESSION_REASONS else 'base'
        if scope is None:
            continue
        lifecycle = state.setdefault(reason, {}).setdefault(scope, {})
        if verified_at > lifecycle.get('verified_at', 0):
            lifecycle['verified_at'] = verified_at
            changed = True
    return changed


def _active_scopes(state, reasons, space, verified_at):
    affected = []
    for reason in reasons:
        scopes = state.get(reason, {})
        if reason in SESSION_REASONS:
            scope = space if scopes.get(space, {}).get('active') else _UNSCOPED
        else:
            scope = 'base'
        lifecycle = scopes.get(scope, {})
        if lifecycle.get('active') and lifecycle.get('observed_at', 0) <= verified_at:
            affected.append((reason, scope, lifecycle))
    return affected
