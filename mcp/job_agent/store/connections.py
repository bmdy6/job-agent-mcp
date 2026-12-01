"""SQLite opening and auxiliary schema ownership. Business policies stay in services.

Read connections never create or migrate. Auxiliary writers preserve the existing
three-file layout, claim transactions and private creation permissions.
"""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
from job_agent.config import job_agent_home, reject_test_production_path


def read_connection(path, *, timeout=5):
    path = Path(path).expanduser().resolve()
    reject_test_production_path(path)
    db = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=timeout)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def usage_ledger():
    home=job_agent_home();home.mkdir(parents=True,exist_ok=True,mode=0o700)
    path=home/'llm-usage.sqlite3'
    fd=os.open(path,os.O_CREAT|os.O_RDWR,0o600);os.close(fd)
    with closing(sqlite3.connect(path,timeout=10,isolation_level=None)) as db:
        db.row_factory=sqlite3.Row
        db.execute('''CREATE TABLE IF NOT EXISTS calls (
            id TEXT PRIMARY KEY,run_id TEXT NOT NULL,purpose TEXT NOT NULL,day TEXT NOT NULL,
            model TEXT NOT NULL,status TEXT NOT NULL,usage_json TEXT NOT NULL,
            cost REAL,currency TEXT)''')
        db.execute('CREATE INDEX IF NOT EXISTS usage_day ON calls(day,purpose)')
        db.execute('CREATE TABLE IF NOT EXISTS alerts(day TEXT PRIMARY KEY)')
        yield db


def generation_connection():
    home = job_agent_home()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = home / 'greeting-generation.sqlite3'
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=5)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, text TEXT, trace TEXT)')
        db.execute('''CREATE TABLE IF NOT EXISTS calls (
            id TEXT PRIMARY KEY, key TEXT NOT NULL, run_id TEXT NOT NULL, day TEXT NOT NULL,
            model TEXT NOT NULL, status TEXT NOT NULL, prompt_tokens INTEGER, completion_tokens INTEGER,
            total_tokens INTEGER, duration_ms INTEGER, error TEXT)''')
        columns={r[1] for r in db.execute('PRAGMA table_info(calls)')}
        if 'usage_json' not in columns:
            db.execute("ALTER TABLE calls ADD COLUMN usage_json TEXT NOT NULL DEFAULT '{}'")
        db.commit()
        return db
    except BaseException:
        db.close()
        raise


class BootstrapAudit:
    """Private append-only journal when no business database exists yet.

    It is not an initialization input and is never imported into business tables.
    Open before dispatch so permission/type errors block all side effects.
    """
    def __init__(self):
        import stat
        home = job_agent_home()
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        logs = home/'logs'
        logs.mkdir(exist_ok=True, mode=0o700)
        self.fd = os.open(logs/'mcp-activity.jsonl',
                          os.O_APPEND | os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(self.fd).st_mode):
                raise OSError('Audit journal must be a regular file')
            os.fsync(self.fd)
        except BaseException:
            self.close()
            raise

    def begin_event(self, record):
        import uuid
        record['call_id'] = uuid.uuid4().hex
        # A durable started record both tests real allocation and preserves
        # evidence if an effect completes but the final append cannot persist.
        self.append_event({**record, 'result': {'status': 'started'}})

    def append_event(self, record):
        import fcntl
        import json
        data = (json.dumps(record, ensure_ascii=False, allow_nan=False)+'\n').encode('utf-8')
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        try:
            size = os.fstat(self.fd).st_size
            if size and os.pread(self.fd, 1, size-1) != b'\n':
                raise OSError('Audit journal has an incomplete trailing record; preserve and inspect it locally')
            while data:
                written = os.write(self.fd, data)
                if written <= 0:
                    raise OSError('Audit journal write failed')
                data = data[written:]
            os.fsync(self.fd)
        finally:
            fcntl.flock(self.fd, fcntl.LOCK_UN)

    def close(self):
        os.close(self.fd)


def open_audit():
    from job_agent.store.database import Store, default_path
    return Store.open_existing() if default_path().exists() else BootstrapAudit()
