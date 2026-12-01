"""Best-effort publication of only the freshly rendered private HTML via SSH."""
import hashlib
from pathlib import Path
import subprocess

from job_agent.config.dashboard import PublishSettings
from job_agent.service.dashboard import generate


# The destination and digest are the only interpolated values, both validated.
# Verify the complete stream before replacing the previous page in place.
INSTALL = '''set -eu
umask 077
path='{path}'
tmp=$(mktemp "${{path}}.tmp.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
cat > "$tmp"
actual=$(sha256sum -- "$tmp")
[ "${{actual%% *}}" = '{digest}' ]
chmod 0640 "$tmp"
mv -fT -- "$tmp" "$path"
'''


def publish(path, settings, *, runner=None):
    """Only a validated destination can receive a single complete HTML file."""
    settings = PublishSettings.model_validate(settings.model_dump())
    if not settings.enabled:
        return False
    local = Path(path)
    if local.suffix.lower() != '.html' or not local.is_file():
        raise ValueError('Dashboard publication requires an HTML file')
    payload = local.read_bytes()
    command = INSTALL.format(path=settings.path, digest=hashlib.sha256(payload).hexdigest())
    run = runner or subprocess.run
    run(['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
         '-o', f'ConnectTimeout={settings.timeout_seconds}', '--', settings.host, command],
        input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=settings.timeout_seconds, check=True)
    return True


def refresh(config, *, now=None):
    """Refresh after an ops poll. Failures return bounded codes and never raise."""
    try:
        path = generate(now=now)
    except Exception:
        return dict(generated=False, published=False, reason_code='dashboard_generation_failed')
    try:
        published = publish(path, config.dashboard.publish)
    except Exception:
        return dict(generated=True, published=False, reason_code='dashboard_publication_failed')
    return dict(generated=True, published=published, reason_code='ok' if published else 'publication_disabled')
