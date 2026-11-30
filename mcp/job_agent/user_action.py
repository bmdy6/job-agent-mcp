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


def account_action(config, store, platform, reason, *, impact, space=None, at=None):
    """Return the incident key and copy, skipping reports older than verified recovery."""
    canonical = account_reason(platform, reason)
    if not canonical:
        return None
    observed = time.time() if at is None else at
    kind = f'ops_account_recovery:{platform}'
    state = store.latest_run(kind) or {}
    scoped = space and canonical in SESSION_REASONS
    if canonical not in state.get('_active', []) or (scoped and space not in state.get('_spaces', {}).get(canonical, [])):
        with (nullcontext() if store.connection.in_transaction else store.transaction()):
            state = store.latest_run(kind) or {}
            if observed > state.get(canonical, 0):
                active = state.setdefault('_active', [])
                if canonical not in active:
                    active.append(canonical)
                if scoped:
                    affected = state.setdefault('_spaces', {}).setdefault(canonical, [])
                    if space not in affected:
                        state.setdefault('_primary_space', {}).setdefault(canonical, affected[0] if affected else space)
                        affected.append(space)
                store.save_run(kind, state)
    recovered = state.get(canonical, 0)
    if observed <= recovered:
        return None
    day = datetime.fromtimestamp(observed, ZoneInfo(config.engine.timezone)).date()
    label = PLATFORM_LABELS[platform]
    problem, next_step = _ACTIONS[canonical]
    space_label = clip(space or config.collect.task_space_name, 80)
    key = f'platform-action:{platform}:{canonical}:{int(recovered*1e6)}:{day}'
    primary = state.get('_primary_space', {}).get(canonical, space)
    scope_line = ''
    if scoped and space != primary:
        key += ':' + sha256(space.encode()).hexdigest()[:24]
        scope_line = f'新增受影响空间：{space_label}\n'
    return (key, f'需要你处理｜{label}：{problem}',
            f'平台：{label}\n{scope_line}影响：{impact}\n'
            f'你要做：{next_step.format(space=space_label)}\n原因码：{reason}')


def current_account_action(store, key):
    """Check an outbox key while holding the notification sender lock."""
    if not key or not key.startswith('platform-action:'):
        return True
    _, platform, reason, generation, *_ = key.split(':')
    state = store.latest_run(f'ops_account_recovery:{platform}') or {}
    return generation == str(int(state.get(reason, 0)*1e6))


def rearm_account_actions(store, platform, reasons, *, space=None):
    """A verified recovery retires pending reminders and allows a real recurrence."""
    if platform not in PLATFORM_LABELS:
        return
    from job_agent.notify import SEND_BUDGET_SECONDS
    from job_agent.store.notifications import notification_sender
    kind = f'ops_account_recovery:{platform}'
    try:
        state = store.latest_run(kind) or {}
        if not any(reason in state.get('_active', []) or state.get('_spaces', {}).get(reason)
                   for reason in reasons):
            return
        with notification_sender(time.monotonic()+SEND_BUDGET_SECONDS+5, store), store.transaction():
            _save_recovery(store, kind, platform, reasons, space)
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning('account action recovery unavailable platform=%s', platform)


def _save_recovery(store, kind, platform, reasons, space):
    state = store.latest_run(kind) or {}
    changed = False
    spaces = state.setdefault('_spaces', {})
    active = state.setdefault('_active', [])
    for reason in reasons:
        affected = spaces.get(reason, [])
        if affected and space not in affected:
            continue
        if affected:
            affected.remove(space)
            changed = True
            if affected:
                continue
        identity = f'platform-action:{platform}:{reason}:{int(state.get(reason, 0)*1e6)}'
        filters = (f'user:{identity}:*', f'ops:user:{identity}:*', f'alert:{identity}:*')
        matched = store.connection.execute(
            "SELECT 1 FROM notifications WHERE dedupe_key GLOB ? OR dedupe_key GLOB ? OR dedupe_key GLOB ? LIMIT 1", filters).fetchone()
        if matched or reason in active:
            store.connection.execute(
                """UPDATE notifications SET status='sent',error='account_action_recovered',next_retry_at=NULL
                   WHERE status<>'sent' AND (dedupe_key GLOB ? OR dedupe_key GLOB ?)""", filters[:2])
            state[reason] = time.time()
            if reason in active:
                active.remove(reason)
            state.get('_primary_space', {}).pop(reason, None)
            changed = True
    if changed:
        store.save_run(kind, state)
