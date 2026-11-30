"""Synthetic platform incident notices using the real SQLite outbox."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.monitor.poller import Monitor
from job_agent.ops.check import problem
from job_agent.ops.controller import Controller, drain
from job_agent.service.safety import telegram_alert
from job_agent.store import Store


class UserActionNotificationTests(unittest.TestCase):
    def test_account_fault_deduplicates_across_sources_in_both_orders(self):
        for ops_first in (True, False):
            with self.subTest(ops_first=ops_first), TemporaryDirectory() as home, \
                    patch.dict(os.environ, JOB_AGENT_HOME=home), Store(Path(home)/'jobs.sqlite3') as store, \
                    patch('job_agent.notify.channel_identity', return_value='fixture'), \
                    patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
                config = Settings(notify={'enabled': True, 'telegram_topics': [
                    'reply', 'reply_reminder', 'delivery_summary', 'user_action'],
                    'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
                ops = Controller(store, config, home, github=Mock())
                monitor = Monitor(None, [], store, config)
                monitor.state = {}

                def report():
                    findings = [problem('boss', 'login_paused', 'mcp/job_agent/monitor/poller.py', user=True),
                                problem('boss', 'login_required', 'mcp/job_agent/service/safety.py', user=True)]
                    ops.discover(dict(problems=findings, run_id='fixture-run'), time.time())
                    drain(store, config)

                if ops_first:
                    report()
                telegram_alert(config, 'boss', 'login_required', '测试采集空间')
                monitor._failure('boss', 'login', reason_code='login_expired')
                if not ops_first:
                    report()
                self.assertEqual(transport.call_count, 1)
                _, title, body, *_ = transport.call_args.args
                self.assertIn('BOSS', title)
                self.assertIn('影响：', body)
                self.assertIn('你要做：在 Ego 空间', body)

                telegram_alert(config, 'zhilian', 'login_required')
                telegram_alert(config, 'boss', 'risk_control')
                self.assertEqual(transport.call_count, 3)
                self.assertIn('手动解除平台暂停', transport.call_args.args[2])

    def test_verified_recovery_rearms_same_day_and_rejects_stale_ops_report(self):
        from job_agent.platforms.session import SessionResult
        from job_agent.service.safety import PlatformSafety

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            safety = PlatformSafety(None, store, config,
                check=lambda *_args: SessionResult('boss', True, '', True, 'professional'))
            op = Controller(store, config, home, github=Mock())
            observed = time.time()
            telegram_alert(config, 'boss', 'login_required')
            safety.inspect('boss')
            older = problem('boss', 'login_paused', 'mcp/job_agent/monitor/poller.py', user=True)
            op.discover(dict(problems=[dict(older, last_seen=observed)], run_id='old-failure'), time.time())
            drain(store, config)
            self.assertEqual(transport.call_count, 1)
            telegram_alert(config, 'boss', 'login_required')
            self.assertEqual(transport.call_count, 2)

            safety.pause('boss')
            safety.inspect('boss')  # A valid login does not lift a risk pause.
            telegram_alert(config, 'boss', 'risk_control_paused')
            self.assertEqual(transport.call_count, 3)
            self.assertTrue(safety.resume('boss')['resumed'])
            safety.pause('boss')
            self.assertEqual(transport.call_count, 4)

    def test_only_affected_space_recovery_rearms_shared_login_alert(self):
        from job_agent.platforms.session import SessionResult
        from job_agent.service.safety import PlatformSafety
        from job_agent.textfmt import split_parts

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            check = lambda *_args: SessionResult('boss', True, '', True, 'professional')
            collect_space = '测试空间' + '😀'*3500
            collection = PlatformSafety(None, store, config, check=check, space_name=collect_space)
            other = PlatformSafety(None, store, config, check=check, space_name='其他空间')
            telegram_alert(config, 'boss', 'login_required', collect_space)
            self.assertEqual(len(split_parts(transport.call_args.args[2])), 1)
            other.inspect('boss')
            telegram_alert(config, 'boss', 'login_required', collect_space)
            self.assertEqual(transport.call_count, 1)
            collection.inspect('boss')
            telegram_alert(config, 'boss', 'login_required', collect_space)
            self.assertEqual(transport.call_count, 2)
