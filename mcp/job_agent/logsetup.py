"""Process logging: a size-rotated file per command, and only warnings on stderr.

launchd redirects stderr to a file it never rotates, so INFO lines go to
$JOB_AGENT_HOME/logs/<command>.log through a RotatingFileHandler instead.
"""
import logging
import os
import stat
import sys
from logging.handlers import RotatingFileHandler


class PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self):
        fd = os.open(self.baseFilename, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError('Log must be a regular file')
            os.fchmod(fd, 0o600)
            return os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors)
        except BaseException:
            os.close(fd)
            raise


def setup_logging(command, *, home=None, max_bytes=5_000_000, backups=5, stderr_enabled=True):
    from job_agent.observability import install_log_context
    install_log_context()
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(name)s run_id=%(run_id)s platform=%(platform)s stage=%(stage)s: %(message)s')
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setFormatter(fmt)
    if home is None:
        stderr.setLevel(logging.INFO)
        root.addHandler(stderr)
        return None
    folder = home / 'logs'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.is_symlink():
        raise OSError('Log directory must not be a symlink')
    folder.chmod(0o700)
    path = folder / f'{command or "job-agent"}.log'
    handler = PrivateRotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups, encoding='utf-8')
    handler.setFormatter(fmt)
    root.addHandler(handler)
    stderr.setLevel(logging.WARNING)
    if stderr_enabled:
        root.addHandler(stderr)
    return path
