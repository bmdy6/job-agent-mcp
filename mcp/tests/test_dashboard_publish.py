"""No network publication: validate arguments and execute remote script locally."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

from pydantic import ValidationError
from job_agent.config import Settings
from job_agent.config.dashboard import PublishSettings
from job_agent.service.dashboard_publish import publish, refresh


class PublicationTests(unittest.TestCase):
    def test_defaults_and_destination_validation(self):
        settings = Settings().dashboard.publish
        self.assertFalse(settings.enabled)
        runner = Mock()
        self.assertFalse(publish('unused.html', settings, runner=runner))
        runner.assert_not_called()
        for host in ('-oProxyCommand=command','host;bad','bad\nname','ssh://host','user@@host','user@-option'):
            with self.subTest(host=host), self.assertRaises(ValidationError):
                PublishSettings(host=host)
        for path in ('relative.html','/tmp/../file.html','/tmp/file.html;command','/tmp/file.html\n','/tmp//file.html','/tmp/x.txt'):
            with self.subTest(path=path), self.assertRaises(ValidationError):
                PublishSettings(path=path)
        with self.assertRaises(ValidationError):
            PublishSettings(enabled=True)

    def test_argv_timeout_failure_and_local_atomic_install(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            # Linux GNU mv -T is modeled locally with an exact argument-checked
            # os.replace shim on macOS; hash/cat/trap and shell are real.
            shim = folder / 'mv'
            shim.write_text('#!/usr/bin/env python3\nimport os, sys\nassert sys.argv[1:3]==["-fT","--"]\nos.replace(sys.argv[3],sys.argv[4])\n')
            shim.chmod(0o700)
            target = folder / 'remote.html'
            target.write_text('previous')
            source = folder / 'local.html'
            source.write_bytes(b'<html>new snapshot</html>')
            settings = PublishSettings(enabled=True, host='operator@example.invalid', path=str(target), timeout_seconds=12)
            # macOS temp dirs can contain mixed case and underscores; strict path supports both.
            env = dict(os.environ, PATH=str(folder)+':'+os.environ['PATH'])
            def execute(argv, **kwargs):
                self.assertEqual(argv[:-1], ['ssh','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=12','--','operator@example.invalid'])
                self.assertEqual(kwargs['timeout'], 12)
                self.assertTrue(kwargs['check'])
                self.assertEqual(kwargs['input'], source.read_bytes())
                return subprocess.run(['sh','-c',argv[-1]], env=env, **kwargs)
            self.assertTrue(publish(source, settings, runner=execute))
            self.assertEqual(target.read_bytes(), source.read_bytes())
            self.assertEqual(target.stat().st_mode & 0o777, 0o640)
            prior = target.read_bytes()
            source.write_bytes(b'changed')
            def truncated(argv, **kwargs):
                return subprocess.run(['sh','-c',argv[-1]], env=env, **{**kwargs, 'input': b'partial'})
            with self.assertRaises(subprocess.CalledProcessError):
                publish(source, settings, runner=truncated)
            self.assertEqual(target.read_bytes(), prior)
            self.assertFalse(list(folder.glob('remote.html.tmp.*')))

    def test_refresh_failure_is_bounded(self):
        config = Settings()
        with patch('job_agent.service.dashboard_publish.generate', side_effect=OSError('secret')):
            self.assertEqual(refresh(config), dict(generated=False,published=False,reason_code='dashboard_generation_failed'))
        with patch('job_agent.service.dashboard_publish.generate', return_value='local.html'), patch('job_agent.service.dashboard_publish.publish', side_effect=subprocess.TimeoutExpired('secret',12)):
            self.assertEqual(refresh(config),dict(generated=True,published=False,reason_code='dashboard_publication_failed'))
        with patch('job_agent.service.dashboard_publish.generate', return_value='local.html'):
            self.assertEqual(refresh(config),dict(generated=True,published=False,reason_code='publication_disabled'))
