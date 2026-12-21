"""Heartbeat watchdog: alert once when the monitor or the daily run goes quiet, then once on recovery.

Runs as its own short-lived process (launchd, every few minutes) so it still works when the
monitor itself has died. It only reads state files and sends notifications; it never touches
a browser or a job site.
"""
from job_agent.observability import observed
import json
import time
from datetime import datetime
from pathlib import Path
from job_agent.store import Store
from job_agent.store.state import read_run
from job_agent.platforms.spec import PLATFORM_LABELS as PLATFORMS


def _read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _stamp(value):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            return None
    return None


def detail(component, step, reason, last, tz='Asia/Shanghai'):
    from job_agent.monitor.diagnostics import local_stamp
    stamp = _stamp(last)
    from job_agent.textfmt import kv
    rendered = local_stamp(stamp, tz) if stamp else '未知'
    return kv([('环节', component), ('步骤', step), ('原因码', reason), ('上次成功', rendered)])


def issue_label(key):
    """monitor_boss -> 监听/BOSS; unknown keys stay as they are."""
    names = {'monitor_missing': '监听未启动', 'monitor_state': '监听状态', 'monitor_stale': '监听卡住',
             'daily_missed': '每日任务没启动', 'daily_stale': '每日任务卡住'}
    if key in names:
        return names[key]
    if key.startswith('monitor_'):
        return '监听/' + PLATFORMS.get(key[len('monitor_'):], key[len('monitor_'):])
    return key


def daily_progress(home, report):
    """Read-only business progress during a long batch; never open/migrate a Store."""
    from job_agent.store.state import snapshot
    progress = _stamp(report.get('last_progress_at')) or _stamp(report.get('started_at')) or 0
    with snapshot(home) as store:
        if store:
            for value in store.latest_business_progress():
                progress = max(progress, _stamp(value) or 0)
    return progress


def problems(config, home, now=None):
    """Return stable issue keys and actionable context from durable state."""
    from job_agent.service.daily_schedule import active, active_start, same_day
    now = time.time() if now is None else now
    obs = config.observability
    found = {}
    from job_agent.config.monitor import in_hours, window_start
    runtime = read_run('monitor', home)
    monitor = config.engine.monitor
    tz = config.engine.timezone
    limit = obs.heartbeat_stale_polls * monitor.interval_minutes * 60

    def awake(hours):
        # Outside allowed hours the monitor is idle by design, not stale. After
        # the window opens, count from the opening time, not last night's poll.
        return window_start(hours, now, tz) if in_hours(hours, now, tz) else None

    opened = awake(monitor.allowed_hours)
    if runtime is None:
        found['monitor_missing'] = detail('监听', 'startup', 'monitor_missing', None)
    else:
        # Legacy files had only last_poll_at. New result-bearing files must never
        # count failed polls as successful work.
        last = _stamp(runtime.get('last_success_at'))
        if last is None and 'result' not in runtime:
            last = _stamp(runtime.get('last_poll_at'))
        baseline = last or _stamp(runtime.get('first_started_at') or runtime.get('started_at')) or 0
        if runtime.get('state') not in ('running', 'starting'):
            found['monitor_state'] = detail('监听', runtime.get('current_step','poll'),
                runtime.get('reason_code') or runtime.get('state'), last)
        elif opened is not None and now-max(baseline, opened) > limit:
            active_rows = [row for platform, row in runtime.get('platforms', {}).items()
                           if platform not in PLATFORMS or monitor.enabled(platform)]
            failure = max(active_rows, key=lambda r: r.get('last_failure_at', 0), default={})
            if failure.get('reason_code') in (None, 'ok'):
                # No platform failed: the loop itself went quiet. Never report "ok" as a cause.
                failure = {'stage': 'poll', 'reason_code': 'no_successful_poll'}
            found['monitor_stale'] = detail('监听', failure.get('stage','poll'), failure['reason_code'], last, tz)
        for platform, row in runtime.get('platforms',{}).items():
            if platform in PLATFORMS and not monitor.enabled(platform):
                continue
            since = awake(monitor.for_platform(platform).allowed_hours) if platform in PLATFORMS else opened
            if since is None:
                continue
            if row.get('busy_starved'):
                found['monitor_'+platform] = detail('监听/'+platform, 'platform_lock',
                    'busy_starved', row.get('last_success_at'), tz)
                continue
            last_ok = _stamp(row.get('last_success_at')) or _stamp(runtime.get('first_started_at') or runtime.get('started_at')) or 0
            if row.get('count') and now-max(last_ok, since)>limit:
                found['monitor_'+platform] = detail('监听/'+platform, row.get('stage','fetch'),
                    row.get('reason_code','poll_failed'), row.get('last_success_at'), tz)
    if config.daily.enabled and active(config, now):
        local_now = datetime.fromtimestamp(now)
        scheduled = local_now.replace(hour=config.daily.hour, minute=config.daily.minute, second=0, microsecond=0)
        baseline = max(scheduled.timestamp(), active_start(config, now))
        report = read_run('daily', home) or {}
        today = same_day(report, now)
        if not (today and report.get('status')=='completed'):
            if not today:
                if now-baseline >= obs.heartbeat_daily_grace_minutes*60:
                    found['daily_missed'] = detail('每日任务', 'startup', 'daily_not_started', report.get('finished_at'))
            else:
                last = daily_progress(home, report)
                if now-max(last, baseline) >= obs.heartbeat_daily_stale_minutes*60:
                    found['daily_stale'] = detail('每日任务', report.get('current_step','unknown'),
                        report.get('reason_code') or report.get('error') or 'no_progress', last)
    return found


@observed('heartbeat')
def run_once(config, home, *, send, now=None):
    """Alert new problems once, announce recoveries once. Returns a summary dict."""
    now = time.time() if now is None else now
    with Store(Path(home)/'jobs.sqlite3') as store:
        state = store.latest_run('heartbeat') or {}
        from job_agent.service.deliver import drain_notifications
        drain_notifications(store, config)
        if config.notify.evening_report.enabled:
            try:
                from job_agent.service.evening_report import send_evening_report
                send_evening_report(store, config, now=now, scheduled=True)
            except Exception:
                import logging
                logging.getLogger(__name__).warning('evening_report failed during heartbeat')
    current = problems(config, home, now)
    alerted, recovered = [], []
    for key, message in current.items():
        entry = state.get(key) or {'since': now, 'alerted': False}
        if (not entry.get('alerted') or now-entry.get('last_alert_at',entry.get('since',now)) >= config.observability.heartbeat_cooldown_minutes*60) and send('⚠️ job-agent 心跳告警', message):
            entry['alerted'] = True
            entry['last_alert_at'] = now
            alerted.append(key)
        state[key] = entry
    for key in [k for k in state if k not in current]:
        entry = state.pop(key)
        if entry.get('alerted'):
            minutes = int((now - entry.get('since', now)) // 60)
            from job_agent.textfmt import kv
            send('✅ job-agent 心跳恢复', kv([('已恢复', issue_label(key)), ('持续', f'约 {minutes} 分钟')]))
            recovered.append(key)
    with Store(Path(home)/'jobs.sqlite3') as store:
        store.save_run('heartbeat', state)
    return {'problems': sorted(current), 'alerted': alerted, 'recovered': recovered}


def notifier(config):
    """Send through every enabled channel; True when at least one channel succeeded."""
    import job_agent.notify as notify

    def send(title, text):
        if not config.notify.enabled:
            return False
        ok = False
        for channel in config.notify.channels.values():
            if channel.enabled and channel.type == 'telegram':
                ok |= bool(notify.send_one(channel, title, text,topic='alert',notify_settings=config.notify).get('success'))
        return ok
    return send
