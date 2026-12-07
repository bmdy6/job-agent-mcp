"""Local cursor recovery only. Website reads remain in the normal locked poller."""
import fcntl
import os
import time

from job_agent.browser.platform_lock import platform_lock, PlatformBusy
from job_agent.config import job_agent_home
from job_agent.monitor.config import load_settings
from job_agent.store.database import Store
from job_agent.store.readonly import snapshot


def catchup(*, platform=None, hours=168, dry_run=False):
    if type(hours) is not int or not 1 <= hours <= 8760:
        raise ValueError('Catchup hours must be between 1 and 8760')
    from job_agent.platforms.spec import PLATFORM_LABELS
    if platform is not None and platform not in PLATFORM_LABELS:
        raise ValueError('Unknown platform')
    _, settings = load_settings()
    platforms = [platform] if platform else [p for p in settings.platforms if settings.enabled(p)]
    result = dict(dry_run=dry_run, hours=hours, platforms={})
    at = time.time()
    if dry_run:
        with snapshot() as store:
            for name in platforms:
                result['platforms'][name] = dict(candidates=len(store.monitor_missing_conversations(name, hours, at=at)), reset=0)
        return result
    # Join the normal per-poll lock, then each platform lock, without opening a
    # browser, enqueueing notifications, or creating/migrating a database.
    fd = os.open(job_agent_home()/'monitor.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**result, 'busy': True}
        with Store.open_existing() as store:
            for name in platforms:
                try:
                    with platform_lock(name), store.transaction():
                        count = store.reset_missing_monitor_conversations(name, hours, at=at)
                        result['platforms'][name] = dict(candidates=count, reset=count, status='ok')
                except PlatformBusy:
                    result['platforms'][name] = dict(candidates=0, reset=0, status='platform_busy')
        return result
    finally:
        os.close(fd)
