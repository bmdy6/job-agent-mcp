"""Offline regression coverage for redacted ops and startup logs."""
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from job_agent.ops.github import GitHub


ROOT = Path(__file__).resolve().parents[2]


class OpsLoggingTests(unittest.TestCase):
    def test_scheduled_github_failure_records_status_without_raw_output(self):
        from job_agent.cli import main

        secret = 'PRIVATE-RESPONSE'
        error = subprocess.CalledProcessError(
            1, ['gh', 'api', secret], output=secret,
            stderr=f'gh: {secret} (HTTP 404)\n',
        )
        github = GitHub('owner/private-repo', runner=Mock(side_effect=error))
        with tempfile.TemporaryDirectory() as tmp:
            stderr, stdout = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, JOB_AGENT_HOME=tmp, JOB_AGENT_OPS_SCHEDULED='1'):
                with patch('job_agent.ops.cli.run', side_effect=lambda _: github.close_issue(167)):
                    with redirect_stderr(stderr), redirect_stdout(stdout):
                        self.assertEqual(main(['ops', 'poll']), 1)
            log = (Path(tmp) / 'logs' / 'ops.log').read_text()
            self.assertIn('action=poll provider=github method=PATCH resource=issue exit_code=1 http_status=404', log)
            self.assertNotIn(secret, log)
            self.assertNotIn('owner/private-repo', log)
            self.assertEqual((stdout.getvalue(), stderr.getvalue()), ('', ''))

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
