"""Local allowlisted support report and private, cold home snapshots. No transports."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile

from job_agent import __version__, runtime_identity
from job_agent.config import job_agent_home, reject_test_production_path
from job_agent.engine.models import Reason
from job_agent.store.connections import read_connection

DATABASES = {
    'jobs.sqlite3': ('jobs', 'deliveries', 'replies', 'notifications', 'delivery_attempts', 'platform_pauses'),
    'llm-usage.sqlite3': ('calls', 'alerts'),
    'greeting-generation.sqlite3': ('calls', 'cache'),
}
EXCLUDED = {'runtime'}  # immutable executable snapshots are reinstalled from a pinned revision
SQLITE_SUFFIXES = {'.sqlite3', '.sqlite', '.db'}


def _regular(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('Only regular files are supported')


def _write(path, data):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _json(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()


def diagnostics(home):
    """Never read free text, configuration, filenames, URLs or notification targets."""
    result = {'format': 1, 'version': __version__, 'source': runtime_identity()['source'], 'databases': {}}
    for name, tables in DATABASES.items():
        path = home / name
        entry = {'present': path.exists()}
        result['databases'][name] = entry
        if not path.exists():
            continue
        _regular(path)
        with closing(read_connection(path)) as db:
            with db:  # Explicit snapshot transaction for related statistics.
                db.execute('BEGIN')
                present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if 'schema_migrations' in present:
                    entry['schema_version'] = db.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0]
                entry['counts'] = {table: db.execute('SELECT COUNT(*) FROM "' + table + '"').fetchone()[0]
                                   for table in tables if table in present}
                if name == 'jobs.sqlite3' and 'deliveries' in present:
                    # Exact enum membership, no pattern matches or persisted free text.
                    entry['reasons'] = {reason.value: db.execute(
                        'SELECT COUNT(*) FROM deliveries WHERE reason_code=?', (reason.value,)).fetchone()[0]
                        for reason in Reason}
                    entry['other_reasons'] = db.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0] - sum(entry['reasons'].values())
    return result


def _walk_error(error):
    raise error


def _files(home):
    """Reject symlinks/special files; do not follow references outside the home."""
    if not home.is_dir():
        raise ValueError('Source home must exist')
    result = []
    for folder, dirs, files in os.walk(home, followlinks=False, onerror=_walk_error):
        parent = Path(folder)
        dirs[:] = sorted(d for d in dirs if not (parent == home and d in EXCLUDED))
        for name in dirs:
            if (parent / name).is_symlink():
                raise ValueError('Resolve data symlinks before making a backup')
        for name in sorted(files):
            path = parent / name
            _regular(path)
            if name.endswith(('.lock', '-wal', '-shm', '-journal')):
                continue
            result.append(path.relative_to(home).as_posix())
    return sorted(result)


def _inventory(home):
    result = {}
    for folder, dirs, files in os.walk(home, followlinks=False, onerror=_walk_error):
        parent = Path(folder)
        dirs[:] = [d for d in dirs if not (parent == home and d in EXCLUDED)]
        for name in files:
            path = parent / name
            if not name.endswith('.lock'):
                info = path.lstat()
                result[path.relative_to(home).as_posix()] = (info.st_size, info.st_mtime_ns)
    return result


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else _hash_stream(stream)


def _hash_stream(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(block)
    return digest.hexdigest()


def _parents(root, relative):
    for part in relative.parts:
        root = root / part
        root.mkdir(mode=0o700, exist_ok=True)


def _copy_file(source, target):
    with source.open('rb') as src:
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as dst:
            shutil.copyfileobj(src, dst)


def _snapshot(source, target):
    if source.suffix in SQLITE_SUFFIXES:
        _write(target, b'')
        with closing(read_connection(source)) as src, closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Database integrity check failed')
    else:
        _copy_file(source, target)


def _outside(source, target):
    canonical_source, canonical_target = source.resolve(), target.resolve()
    if (canonical_target == canonical_source or canonical_source in canonical_target.parents
            or canonical_target in canonical_source.parents):
        raise ValueError('Source and destination must be separate trees')
    if target.exists() or target.is_symlink():
        raise ValueError('Destination must not exist')


def backup(home, destination, *, writers_stopped=False):
    if not writers_stopped:
        raise ValueError('Stop every writer before backing up all databases')
    _outside(home, destination)
    names = _files(home)
    # Metadata detects accidental concurrent writes, not a substitute for quiescence.
    before = _inventory(home)
    stage = Path(tempfile.mkdtemp(prefix='.private-backup-', dir=destination.parent))
    try:
        data = stage / 'data'
        data.mkdir(mode=0o700)
        manifest = {'format': 1, 'version': __version__, 'writers_stopped': True, 'files': {}}
        for name in names:
            target = data / name
            _parents(data, Path(name).parent)
            _snapshot(home / name, target)
            manifest['files'][name] = _digest(target)
        after = _inventory(home)
        if before != after:
            raise ValueError('Data changed during backup; stop all writers and retry')
        _write(stage / 'manifest.json', _json(manifest))
        _outside(home, destination)
        stage.rename(destination)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {'created': True, 'files': len(names), 'private': True}


def restore(source, destination, *, writers_stopped=False, confirm=False):
    _outside(source, destination)
    _regular(source / 'manifest.json')
    manifest = json.loads((source / 'manifest.json').read_text())
    if (not isinstance(manifest, dict) or manifest.get('format') != 1
            or manifest.get('writers_stopped') is not True or not isinstance(manifest.get('files'), dict)):
        raise ValueError('Unsupported or incomplete backup')
    files = manifest['files']
    for name, digest in files.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            raise ValueError('Invalid backup inventory')
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or relative.as_posix() != name:
            raise ValueError('Invalid backup member')
        path = source / 'data' / relative
        if path.resolve() != path.absolute():
            raise ValueError('Backup member must not traverse symlinks')
        _regular(path)
        if path.suffix in SQLITE_SUFFIXES:
            for suffix in ('-wal', '-shm', '-journal'):
                sidecar = path.with_name(path.name + suffix)
                if sidecar.exists() or sidecar.is_symlink():
                    raise ValueError('Backup database must not have SQLite sidecars')
        if _digest(path) != digest:
            raise ValueError('Backup checksum mismatch')
    if not confirm:
        return {'preview': True, 'files': len(files), 'destination_must_be_new': True}
    if not writers_stopped:
        raise ValueError('Stop every writer before restoring; do not start services automatically')
    destination.mkdir(mode=0o700)  # exclusive; never overwrite a populated home
    try:
        for name in files:
            target = destination / name
            _parents(destination, Path(name).parent)
            # Snapshots are already standalone databases. Never reopen them through
            # SQLite here: only the main-file bytes were covered by the manifest.
            _copy_file(source / 'data' / name, target)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return {'restored': True, 'files': len(files), 'services_started': False}


def add_parser(sub):
    parser = sub.add_parser('privacy', help='Preview local diagnostics or private backup/restore; no upload or deletion')
    parser.add_argument('privacy_action', choices=('diagnostics', 'backup', 'restore'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--source', type=Path, help='Private backup directory, only for restore')
    parser.add_argument('--confirm', action='store_true')
    parser.add_argument('--writers-stopped', action='store_true', help='Attest ALL writers are stopped; this command does not stop them')


def run(args):
    try:
        home = job_agent_home().resolve()
        reject_test_production_path(home)
        output = args.output.expanduser().absolute() if args.output else None
        if output:
            reject_test_production_path(output)
        if args.privacy_action == 'restore':
            if not args.source or not output:
                raise ValueError('Restore requires source and output')
            source = args.source.expanduser().resolve()
            reject_test_production_path(source)
            result = restore(source, output, confirm=args.confirm, writers_stopped=args.writers_stopped)
        elif args.privacy_action == 'diagnostics':
            result = diagnostics(home)
            if args.confirm:
                if not output:
                    raise ValueError('Export requires output')
                _outside(home, output)
                _write(output, _json(result))
        else:
            result = {'preview': True, 'files': len(_files(home)), 'excluded': sorted(EXCLUDED),
                      'requires_all_writers_stopped': True, 'contains_secrets': True}
            if args.confirm:
                if not output:
                    raise ValueError('Backup requires output')
                result = backup(home, output, writers_stopped=args.writers_stopped)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as error:
        # Contain ALL errors here: the CLI's generic observer can send alerts.
        # Do not echo paths, database text or credential values from exceptions.
        print(json.dumps({'error': type(error).__name__, 'action': args.privacy_action,
                          'hint': 'Check permissions, integrity, new destination and writer quiescence; see docs/privacy.md'}))
        return 1
