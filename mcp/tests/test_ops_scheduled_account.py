"""Synthetic scheduled account incidents; no providers or production state."""
from datetime import datetime
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.ops.controller import Controller, _poll, state
from job_agent.store import Store

AT = datetime.fromisoformat('2030-01-07T21:40:00+08:00').timestamp()


class ScheduledAccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=str(self.home), JOB_AGENT_TESTING='1')
        env.start(); self.addCleanup(env.stop)
        self.store = Store(self.home/'jobs.sqlite3')
        self.addCleanup(self.store.close)
        self.config = Settings(notify={'enabled': True, 'channels': {
            'tg': {'enabled': True, 'type': 'telegram', 'chat_id': 'synthetic'}}},
            ops={'enabled': True, 'replies': True, 'check_times': ['21:30'], 'reply_times': []})
        self.store.save_run('monitor', {'platforms': {'boss': {
            'count': 3, 'reason_code': 'risk_control', 'last_failure': {'at': AT}}}})

    def poll(self):
        # Keep real collect/discover/outbox/slot logic; no controller external effects.
        with patch.object(Controller, 'tick'), patch('job_agent.notify.send_one', side_effect=AssertionError('network')):
            return _poll(self.store, self.config, self.home, AT)

    def test_due_slot_registers_account_once_and_advances(self):
        self.poll()
        self.assertIn('2030-01-07:check:21:30', state(self.store)['slots'])
        self.assertIsNotNone(self.store.latest_run('ops_check'))
        account = self.store.latest_run('ops_account_recovery:boss')
        self.assertTrue(account['risk_control']['base']['active'])
        before = self.store.connection.execute('SELECT count(*) FROM notifications').fetchone()[0]
        self.poll()
        self.assertEqual(self.store.connection.execute('SELECT count(*) FROM notifications').fetchone()[0], before)

    def test_failure_rolls_back_account_report_outbox_and_slot(self):
        original = self.store.save_run
        def save(kind, *args, **kwargs):
            if kind == 'ops_check':
                raise ValueError('synthetic local failure')
            return original(kind, *args, **kwargs)
        with patch.object(self.store, 'save_run', side_effect=save):
            with self.assertRaises(ValueError):
                self.poll()
        self.assertIsNone(self.store.latest_run('ops_account_recovery:boss'))
        self.assertIsNone(self.store.latest_run('ops_check'))
        self.assertNotIn('2030-01-07:check:21:30', state(self.store)['slots'])
        self.assertEqual(self.store.connection.execute('SELECT count(*) FROM notifications').fetchone()[0], 0)

    def test_disabled_check_and_reply_bypass_sender(self):
        for kind in ('check', 'reply'):
            with self.subTest(kind=kind):
                self.config.notify.enabled = kind == 'reply'
                self.config.ops.check_times = ['21:30'] if kind == 'check' else []
                self.config.ops.reply_times = ['21:31'] if kind == 'reply' else []
                control = Controller(self.store, self.config, self.home)
                with patch('job_agent.store.notifications.notification_sender',
                           side_effect=AssertionError('unnecessary sender lock')), \
                     patch.object(control, 'tick', wraps=control.tick) as tick:
                    result = _poll(self.store, self.config, self.home, AT, controller=control)
                tick.assert_called_once()
                self.assertEqual(result['status'], 'completed')
                self.assertIn(f'2030-01-07:{kind}:21:{"30" if kind == "check" else "31"}',
                              state(self.store)['slots'])

    def test_sender_acquisition_timeout_defers_only_check_then_retries_once(self):
        self.config.ops.reply_times = ['21:31']
        control = Controller(self.store, self.config, self.home)
        # Exercise the real sender acquisition loop with a held flock and expired budget.
        with patch('job_agent.store.notifications.fcntl.flock', side_effect=BlockingIOError), \
             patch('job_agent.notify.SEND_BUDGET_SECONDS', -5), \
             patch.object(control, 'tick', wraps=control.tick) as tick, \
             self.assertLogs('job_agent.ops.controller', level='WARNING') as captured:
            result = _poll(self.store, self.config, self.home, AT, controller=control)
        self.assertEqual(captured.output, [
            'WARNING:job_agent.ops.controller:ops scheduled check deferred '
            'reason_code=notification_sender_busy slot=21:30'])
        tick.assert_called_once()
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['deferred_slots'], ['2030-01-07:check:21:30'])
        self.assertNotIn('2030-01-07:check:21:30', state(self.store)['slots'])
        self.assertIn('2030-01-07:reply:21:31', state(self.store)['slots'])
        self.assertIsNone(self.store.latest_run('ops_check'))
        self.assertIsNone(self.store.latest_run('ops_account_recovery:boss'))
        self.assertEqual(self.store.connection.execute('SELECT count(*) FROM notifications').fetchone()[0], 0)
        self.poll()
        before = self.store.connection.execute('SELECT count(*) FROM notifications').fetchone()[0]
        self.assertGreater(before, 0)
        self.assertIn('2030-01-07:check:21:30', state(self.store)['slots'])
        self.assertIsNotNone(self.store.latest_run('ops_account_recovery:boss'))
        self.poll()
        self.assertEqual(self.store.connection.execute('SELECT count(*) FROM notifications').fetchone()[0], before)

    def test_check_body_timeout_is_not_acquisition_deferral(self):
        with patch('job_agent.ops.controller.run_check', side_effect=TimeoutError('synthetic')), \
             patch.object(Controller, 'tick') as tick, self.assertRaises(TimeoutError):
            _poll(self.store, self.config, self.home, AT)
        tick.assert_not_called()
        self.assertNotIn('2030-01-07:check:21:30', state(self.store)['slots'])

    def test_unlocked_transaction_remains_rejected(self):
        from job_agent.user_action import account_action
        with self.store.transaction(), self.assertRaises(RuntimeError):
            account_action(self.config, self.store, 'boss', 'risk_control', impact='synthetic', at=AT)

    def test_sender_scope_is_connection_specific_and_released_on_error(self):
        import time
        from job_agent.store.notifications import notification_sender, notification_sender_held
        with Store(self.home/'other.sqlite3') as other:
            with self.assertRaises(ValueError):
                with notification_sender(time.monotonic()+1, self.store):
                    self.assertTrue(notification_sender_held(self.store))
                    self.assertFalse(notification_sender_held(other))
                    with notification_sender(time.monotonic()+1, self.store):
                        self.assertTrue(notification_sender_held(self.store))
                    raise ValueError('synthetic')
            self.assertFalse(notification_sender_held(self.store))
            with notification_sender(time.monotonic()+1, self.store):
                self.assertTrue(notification_sender_held(self.store))

    def test_real_launcher_dispatches_scheduled_cli_and_completes_due_slot(self):
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[2]
        # Enabled account notices with zero channels exercise registration without transport.
        (self.home/'config.yaml').write_text('''notify:
  enabled: true
  channels: {}
ops:
  enabled: true
  check_times: ["21:30"]
  reply_times: []
''')
        script = '''
import importlib.util
import os
from pathlib import Path
import sys
from unittest.mock import patch
from job_agent.cli import main
spec = importlib.util.spec_from_file_location('ops_launch', Path(sys.argv[1])/'scripts/ops-launch.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
def execute(executable, argv, env):
    assert argv == [executable, 'ops', 'poll']
    assert env['JOB_AGENT_OPS_SCHEDULED'] == '1'
    os.environ.update(env)
    with patch('job_agent.ops.cli.time.time', return_value=float(sys.argv[2])):
        raise SystemExit(main(argv[1:]))
with patch('os.execve', side_effect=execute):
    launcher.main()
'''
        result = subprocess.run([sys.executable, '-c', script, str(root), str(AT)],
                                env=dict(os.environ), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn('2030-01-07:check:21:30', state(self.store)['slots'])
        self.assertIsNotNone(self.store.latest_run('ops_check'))
