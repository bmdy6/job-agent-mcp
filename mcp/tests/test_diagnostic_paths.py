"""Settings shorthand and business-progress status use the read-only service path."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_agent.cli import main
from job_agent.service.heartbeat import daily_progress
from job_agent.service.read_tools import daily_status
from job_agent.store import Store


class DiagnosticPathTests(unittest.TestCase):
    def test_settings_shortcuts_are_resolved_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,JOB_AGENT_HOME=tmp):
            for section,path in [('monitor','engine.monitor'),('greeting','greetings')]:
                output=io.StringIO()
                with contextlib.redirect_stdout(output):code=main(['settings','show',section])
                self.assertEqual(code,0)
                result=json.loads(output.getvalue())
                self.assertIn('settings',result)
                self.assertIn('paths',result)
                self.assertEqual(result['paths'],[path])
                from job_agent.service.settings import get_settings
                self.assertEqual(result['settings'],get_settings(path)['settings'])
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_daily_status_uses_durable_business_progress_and_keeps_report_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,JOB_AGENT_HOME=tmp):
            report={'status':'running','started_at':1000,'last_progress_at':1100}
            with Store() as store:
                store.save_run('daily',report)
                from job_agent.store.automation import AutomationRepository
                AutomationRepository(store).record('boss','collect',1200,{})
                AutomationRepository(store).record('boss','monitor',1300,{})
            expected=daily_progress(Path(tmp),report)
            before=(Path(tmp)/'jobs.sqlite3').read_bytes()
            status=daily_status()
            self.assertEqual(status['last_business_progress_at'],expected)
            self.assertEqual(expected,1200)
            self.assertEqual(status['last_progress_at'],1100)
            self.assertEqual(before,(Path(tmp)/'jobs.sqlite3').read_bytes())

    def test_empty_daily_status_does_not_create_database(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,JOB_AGENT_HOME=tmp):
            self.assertEqual(daily_status(),{})
            self.assertFalse((Path(tmp)/'jobs.sqlite3').exists())
