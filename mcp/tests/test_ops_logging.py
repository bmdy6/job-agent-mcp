"""Offline regression coverage for redacted ops and startup logs."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class OpsLoggingTests(unittest.TestCase):
    def test_scheduled_github_failure_records_status_without_raw_output(self):
        # Run the CLI like LaunchAgent does, without logging handlers or uncollected
        # resources from earlier tests in the same interpreter.
        script = """
import subprocess
from unittest.mock import Mock, patch
from job_agent.cli import main
from job_agent.ops.github import GitHub

secret = 'PRIVATE-RESPONSE'
error = subprocess.CalledProcessError(
    1, ['gh', 'api', secret], output=secret,
    stderr=f'gh: {secret} (HTTP 404)\\n',
)
github = GitHub('owner/private-repo', runner=Mock(side_effect=error))
with patch('job_agent.ops.cli.run', side_effect=lambda _: github.close_issue(167)):
    raise SystemExit(main(['ops', 'poll']))
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, '-c', script],
                                    capture_output=True, text=True, timeout=5,
                                    env={**os.environ, 'JOB_AGENT_HOME': tmp, 'JOB_AGENT_OPS_SCHEDULED': '1'})
            self.assertEqual(result.returncode, 1)
            log = (Path(tmp) / 'logs' / 'ops.log').read_text()
            self.assertIn('action=poll provider=github method=PATCH resource=issue exit_code=1 http_status=404', log)
            self.assertNotIn('PRIVATE-RESPONSE', log)
            self.assertNotIn('owner/private-repo', log)
            self.assertEqual((result.stdout, result.stderr), ('', ''))

    def test_launch_configuration_error_uses_private_rotating_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'config.yaml').write_text('PRIVATE-PARSE-CONTENT: [')
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/ops-launch.py')],
                                    capture_output=True, text=True, timeout=5,
                                    env={**os.environ, 'JOB_AGENT_HOME': tmp})
            self.assertEqual(result.returncode, 1)
            self.assertEqual((result.stdout, result.stderr), ('', ''))
            log = (home / 'logs' / 'ops-launcher.log').read_text()
            self.assertIn('ops launcher failed error_type=ParserError', log)
            self.assertNotIn('PRIVATE-PARSE-CONTENT', log)


    def test_scheduled_local_failure_records_code_frames_without_private_text(self):
        script = """
from unittest.mock import patch
from job_agent.cli import main
from job_agent.config import Settings
from job_agent.ops.controller import poll
with patch('job_agent.ops.cli.run', side_effect=lambda _: poll(None, Settings(), None, 0)), \
     patch('job_agent.ops.controller._poll', side_effect=RuntimeError('PRIVATE-RESPONSE')):
    raise SystemExit(main(['ops', 'poll']))
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, '-c', script],
                                    capture_output=True, text=True, timeout=5,
                                    env={**os.environ, 'JOB_AGENT_HOME': tmp, 'JOB_AGENT_OPS_SCHEDULED': '1'})
            self.assertEqual(result.returncode, 1)
            log = (Path(tmp) / 'logs' / 'ops.log').read_text()
            self.assertIn('error_type=RuntimeError', log)
            self.assertRegex(log, r'frames=.*job_agent/ops/controller.py:[0-9]+')
            self.assertNotIn('PRIVATE-RESPONSE', log)
            self.assertNotIn(str(ROOT), log)
            self.assertNotIn(tmp, log)
            self.assertEqual((result.stdout, result.stderr), ('', ''))
