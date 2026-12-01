"""Public, synthetic regressions for storage ownership and dispatch isolation."""
import ast
import asyncio
from contextlib import closing
import importlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from job_agent.store import Store, SCHEMA_VERSION
from job_agent.store.database import MIGRATIONS
from job_agent.store.readonly import ReadStore


class StorageContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, JOB_AGENT_HOME=self.tmp.name, JOB_AGENT_TESTING='1')
        self.env.start()
        self.addCleanup(self.env.stop)
        self.path = self.home/'jobs.sqlite3'

    def call(self):
        from job_agent.server import mcp
        return asyncio.run(mcp.call_tool('search_jobs', {}))

    def test_missing_dispatch_does_not_initialize(self):
        with self.assertRaisesRegex(Exception, 'initializ'):
            self.call()
        self.assertFalse(self.path.exists())
        with self.assertRaisesRegex(sqlite3.OperationalError, 'initializ'):
            ReadStore()
        self.assertFalse(self.path.exists())

    def test_read_dispatch_only_appends_sanitized_event(self):
        with Store() as store:
            store.upsert_job(platform='boss', platform_job_id='synthetic', title='Synthetic')
            before = tuple(store.connection.iterdump())
        self.call()
        with Store() as store:
            after = tuple(store.connection.iterdump())
            clean = lambda rows: tuple(x for x in rows if not x.startswith('INSERT INTO "events"'))
            self.assertEqual(clean(before), clean(after))
            self.assertEqual(len(store.events()), 1)
            self.assertEqual(store.events()[0]['tool'], 'search_jobs')

    def test_old_and_future_dispatch_never_migrates(self):
        for version in (1, 6, SCHEMA_VERSION+1):
            with self.subTest(version=version):
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute(f'PRAGMA user_version={version}')
                    db.commit()
                    before = tuple(db.iterdump())
                with self.assertRaisesRegex(Exception, 'schema'):
                    self.call()
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], version)
                    self.assertEqual(tuple(db.iterdump()), before)
                self.path.unlink()

    def test_explicit_upgrade_preserves_synthetic_queries(self):
        with closing(sqlite3.connect(self.path)) as db:
            for target, statements in MIGRATIONS:
                if target > 6:
                    break
                for sql in statements:
                    db.execute(sql)
                db.execute(f'PRAGMA user_version={target}')
            db.execute("INSERT INTO jobs(platform,platform_job_id,title,collected_at) VALUES('boss','old','Synthetic','2026-01-01')")
            db.commit()
            query = 'SELECT platform,title,COUNT(*) FROM jobs GROUP BY platform,title'
            expected = db.execute(query).fetchall()
        with self.assertRaises(ValueError):
            self.call()
        with Store(migrate=True) as store:
            self.assertEqual([tuple(r) for r in store.connection.execute(query)], expected)
        self.call()

    def test_service_cannot_own_connections_or_ddl(self):
        for path in (Path(__file__).parents[1]/'job_agent/service').glob('*.py'):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertFalse(isinstance(node.func.value, ast.Name) and
                                     node.func.value.id == 'sqlite3' and node.func.attr == 'connect', path.name)
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotRegex(node.value.upper(), r'\b(?:CREATE|ALTER) TABLE\b', path.name)

    def test_import_orders(self):
        for names in (('scoring','database'), ('database','scoring')):
            subprocess.run([sys.executable, '-c', '\n'.join(
                'import job_agent.store.'+name for name in names)], check=True)
        scoring = importlib.import_module('job_agent.store.scoring')
        self.assertNotIn('from job_agent.store.database import', Path(scoring.__file__).read_text())

    def test_auxiliary_claims_and_legacy_schema_survive_reopen(self):
        from job_agent.service.greeting_cache import GreetingCache
        from job_agent.service.llm_usage import ledger
        from job_agent.store.connections import read_connection
        generation = self.home/'greeting-generation.sqlite3'
        # A public synthetic copy of the pre-usage_json generation schema.
        with closing(sqlite3.connect(generation)) as db:
            db.execute('CREATE TABLE cache(key TEXT PRIMARY KEY,text TEXT,trace TEXT)')
            db.execute('''CREATE TABLE calls(id TEXT PRIMARY KEY,key TEXT NOT NULL,
                run_id TEXT NOT NULL,day TEXT NOT NULL,model TEXT NOT NULL,status TEXT NOT NULL,
                prompt_tokens INTEGER,completion_tokens INTEGER,total_tokens INTEGER,
                duration_ms INTEGER,error TEXT)''')
            db.execute("INSERT INTO cache VALUES('saved','synthetic','{}')")
            db.commit()
        with GreetingCache() as cache:
            self.assertEqual(cache.claim('saved'), ('synthetic', {}))
            self.assertIsNone(cache.claim('interrupted'))
            ident = cache.reserve_call('interrupted','run','fake-model',1,'UTC')
            self.assertIsNotNone(ident)
        with GreetingCache() as cache:
            self.assertEqual(cache.claim('interrupted')[1]['reason'], 'generation_in_progress_or_interrupted')
            self.assertIsNone(cache.reserve_call('interrupted','run','fake-model',1,'UTC'))
        with ledger() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("INSERT INTO calls VALUES('claim','run','scoring','2026-01-01','fake','in_progress','{}',NULL,NULL)")
            db.commit()
        with ledger() as db:
            self.assertEqual(db.execute('SELECT status FROM calls').fetchone()[0], 'in_progress')
        with closing(read_connection(generation)) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('DELETE FROM cache')
        self.assertFalse(self.path.exists())
        self.assertEqual({p.name for p in self.home.glob('*.sqlite3')},
                         {'greeting-generation.sqlite3','llm-usage.sqlite3'})

    def test_bootstrap_diagnostics_and_audit_failure_boundary(self):
        import json
        from job_agent.server import mcp
        from job_agent.service import read_tools
        journal = self.home/'logs/mcp-activity.jsonl'
        with patch.object(read_tools, 'status', return_value={}):
            asyncio.run(mcp.call_tool('status', {}))
        self.assertFalse(self.path.exists())
        rows = [json.loads(line) for line in journal.read_text().splitlines()]
        self.assertEqual([row['result']['status'] for row in rows], ['started', 'ok'])
        self.assertEqual(rows[0]['call_id'], rows[1]['call_id'])
        self.assertEqual(rows[0]['tool'], 'status')
        self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
        journal.unlink()
        journal.mkdir()
        with patch.object(read_tools, 'status') as tool:
            with self.assertRaises(OSError):
                asyncio.run(mcp.call_tool('status', {}))
            tool.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_bootstrap_concurrent_appends(self):
        import json
        code = '''from job_agent.store.connections import BootstrapAudit
journal = BootstrapAudit()
try:
    for i in range(20):
        journal.append_event({'time':'synthetic','tool':'status','index':i})
finally:
    journal.close()
'''
        processes = [subprocess.Popen([sys.executable, '-c', code]) for _ in range(2)]
        for process in processes:
            self.assertEqual(process.wait(timeout=20), 0)
        rows = (self.home/'logs/mcp-activity.jsonl').read_text().splitlines()
        self.assertEqual(len(rows), 40)
        self.assertTrue(all(json.loads(row)['tool'] == 'status' for row in rows))
        self.assertFalse(self.path.exists())

    def test_bootstrap_disk_full_blocks_tool_before_effect(self):
        from job_agent.server import mcp
        from job_agent.service import read_tools
        with patch('job_agent.store.connections.os.write', side_effect=OSError('synthetic disk full')):
            with patch.object(read_tools, 'status') as tool:
                with self.assertRaises(OSError):
                    asyncio.run(mcp.call_tool('status', {}))
                tool.assert_not_called()

    def test_bootstrap_partial_record_blocks_later_dispatch(self):
        from job_agent.store.connections import BootstrapAudit
        from job_agent.server import mcp
        from job_agent.service import read_tools
        journal = BootstrapAudit()
        real_write = os.write
        writes = 0
        def partial_then_full(fd, data):
            nonlocal writes
            writes += 1
            if writes == 1:
                return real_write(fd, data[:8])
            raise OSError('synthetic disk full')
        try:
            with patch('job_agent.store.connections.os.write', side_effect=partial_then_full):
                with self.assertRaises(OSError):
                    journal.append_event({'time':'synthetic','tool':'status'})
        finally:
            journal.close()
        path = self.home/'logs/mcp-activity.jsonl'
        fragment = path.read_bytes()
        with patch.object(read_tools, 'status') as tool:
            with self.assertRaisesRegex(OSError, 'incomplete'):
                asyncio.run(mcp.call_tool('status', {}))
            tool.assert_not_called()
        self.assertEqual(path.read_bytes(), fragment)
