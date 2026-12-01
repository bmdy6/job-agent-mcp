"""Owned job collection, scoring, delivery and monitoring."""

__version__ = "0.2.0"


def runtime_identity():
    """Report only verified provenance; never infer a revision from the caller cwd."""
    from importlib.metadata import PackageNotFoundError, distribution, version
    import json
    import os
    from pathlib import Path
    import re
    import subprocess

    revision = 'unknown'
    dirty = 'unknown'
    module_path = Path(__file__).resolve()
    source = module_path.parents[2]
    # A wheel has no checkout marker. Do not inspect an enclosing application's Git.
    if (source / '.git').exists() and (source / 'mcp/pyproject.toml').is_file():
        try:
            def git(*args):
                return subprocess.check_output(['git', '-C', str(source), *args],
                    stderr=subprocess.DEVNULL, text=True, timeout=2).strip()
            if Path(git('rev-parse', '--show-toplevel')).resolve() == source:
                revision = git('rev-parse', 'HEAD')
                dirty = bool(git('status', '--porcelain', '--untracked-files=normal'))
        except (OSError, subprocess.SubprocessError):
            revision, dirty = 'unknown', 'unknown'
    else:
        try:
            dist = distribution('job-agent-mcp')
            if Path(dist.locate_file('job_agent/__init__.py')).resolve() == module_path:
                direct = json.loads(dist.read_text('direct_url.json') or '{}')
                vcs = direct.get('vcs_info', {})
                if vcs.get('vcs') == 'git':
                    revision = vcs.get('commit_id', 'unknown')
        except (PackageNotFoundError, OSError, ValueError, TypeError, AttributeError):
            pass
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40,64}', revision):
        revision = 'unknown'
    try:
        sdk = version('mcp')
    except PackageNotFoundError:
        sdk = 'unknown'
    return {'version': __version__, 'sdk': sdk, 'source': revision,
            'dirty': dirty, 'pid': os.getpid()}


def version_banner():
    identity = runtime_identity()
    return 'job-agent-mcp ' + identity.pop('version') + ' ' + ' '.join(
        f'{key}={value}' for key, value in identity.items())
