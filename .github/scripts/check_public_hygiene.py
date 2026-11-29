"""Deterministic public-tree hygiene checks; findings never print sensitive text.

Scan Git-tracked paths, including force-added ignored files. This is a small,
explicit pattern check, not a complete secret scanner or a privacy guarantee.
"""
from pathlib import Path, PurePosixPath
import re
import subprocess

# Generic documentation placeholders are allowed; actual user names are not.
PERSONAL_PATH = re.compile(r'/(?:Users|home)/([^/\s<>"\x27`]+)')
PLACEHOLDER_USERS = {'example', 'user', 'username', 'test', 'test-user', 'demo'}
SECRET = re.compile(
    r'\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b'
    r'|\bgh[pousr]_[A-Za-z0-9]{30,}\b'
    r'|\bgithub_pat_[A-Za-z0-9_]{30,}\b'
    r'|-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----'
    r'|\bAKIA[A-Z0-9]{16}\b'
)
PRODUCTION_DIRS = {'.job-agent', 'data', 'resumes', 'experience', 'companies'}
PRODUCTION_NAMES = {'.env', 'config.yaml', 'applications.jsonl', 'activity.jsonl',
                    'sync-log.jsonl', 'notified.jsonl', 'notified.lock', 'cookies.json'}


def inspect_repository(root):
    root = Path(root)
    tracked = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z']).decode().split('\0')
    findings = []
    for name in filter(None, tracked):
        path = PurePosixPath(name)
        reasons = []
        # Synthetic test fixtures can include production-like file names, but do
        # not exempt secrets or personal absolute paths from content checks.
        fixture = path.parts[:3] == ('mcp', 'tests', 'fixtures')
        if not fixture and (
            any(part in PRODUCTION_DIRS for part in path.parts[:-1])
            or path.name in PRODUCTION_NAMES
            or re.fullmatch(r'result.*\.md', path.name)
            or re.fullmatch(r'resume.*\.(?:pdf|docx?|md)', path.name) and path.name != 'resume.example.md'
            or re.search(r'\.(?:db|sqlite|sqlite3)(?:-.*)?$', path.name)
        ):
            reasons.append('production-state or personal-artifact filename')
        local = root / name
        if local.is_symlink():
            # Never follow a tracked symlink to read files outside the tree.
            import os
            text = os.readlink(local)
        else:
            raw = local.read_bytes()
            if b'\0' in raw:
                text = ''  # Binary privacy requires human review.
            else:
                text = raw.decode('utf-8', errors='replace')
        if any(match[1] not in PLACEHOLDER_USERS for match in PERSONAL_PATH.finditer(text)):
            reasons.append('personal absolute path')
        if SECRET.search(text):
            reasons.append('credential-shaped content')
        if reasons:
            findings.append(f'{name}: ' + ', '.join(reasons))
    return findings


if __name__ == '__main__':
    findings = inspect_repository(Path(__file__).resolve().parents[2])
    if findings:
        raise SystemExit('\n'.join(findings))
    print('Public hygiene: tracked production artifacts, personal absolute paths and obvious credential patterns checked.')
