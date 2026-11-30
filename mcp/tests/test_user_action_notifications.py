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
    def test_unscoped_self_check_and_verified_space_in_both_orders(self):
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
                telegram_alert(config, 'boss', 'login_required', monitor.settings.task_space_name)
                monitor._failure('boss', 'login', reason_code='login_expired')
                if not ops_first:
                    report()
                self.assertEqual(transport.call_count, 2 if ops_first else 1)
                if ops_first:
                    generic = transport.call_args_list[0].args[2]
                    self.assertIn('具体 Ego 空间尚未确认', generic)
                    self.assertNotIn(config.collect.task_space_name, generic)
                _, title, body, *_ = transport.call_args.args
                self.assertIn('BOSS', title)
                self.assertIn('影响：', body)
                self.assertIn(f'你要做：在 Ego 空间「{monitor.settings.task_space_name}」', body)

                telegram_alert(config, 'zhilian', 'login_required')
                telegram_alert(config, 'boss', 'risk_control')
                self.assertEqual(transport.call_count, 4 if ops_first else 3)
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

    def test_newly_affected_space_gets_one_additional_notice(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            monitor = Monitor(None, [], store, config)
            monitor.state = {}
            monitor_space = monitor.settings.task_space_name
            telegram_alert(config, 'boss', 'login_required', '测试采集空间')
            monitor._failure('boss', 'login', reason_code='login_expired')
            telegram_alert(config, 'boss', 'login_required', monitor_space)
            telegram_alert(config, 'boss', 'login_required', '测试采集空间')

            self.assertEqual(transport.call_count, 2)
            bodies = [call.args[2] for call in transport.call_args_list]
            self.assertIn('在 Ego 空间「测试采集空间」登录', bodies[0])
            self.assertIn(f'在 Ego 空间「{monitor_space}」登录', bodies[1])
            self.assertIn('新增受影响空间', bodies[1])

    def test_recovered_key_selected_before_enqueue_is_never_sent(self):
        from job_agent.notify import send_one
        from job_agent.user_action import SESSION_REASONS, account_action, rearm_account_actions

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            channel = config.notify.channels['tg']
            key, title, body = account_action(config, store, 'boss', 'login_required',
                                              impact='暂停', space='测试空间')

            rearm_account_actions(store, 'boss', SESSION_REASONS, space='测试空间')
            result = send_one(channel, title, body, dedupe_key=key, topic='user_action',
                              notify_settings=config.notify)
            self.assertTrue(result.get('suppressed'))
            transport.assert_not_called()
            self.assertFalse(store.notifications())

    def test_recovery_waits_for_an_in_flight_attempt_but_prevents_later_sends(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        from threading import Event

        from job_agent.notify import send_one
        from job_agent.user_action import SESSION_REASONS, account_action, rearm_account_actions

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'):
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            key, title, body = account_action(config, store, 'boss', 'login_required',
                                              impact='暂停', space='测试空间')
            sending, finish_transport, recovering = Event(), Event(), Event()

            def transport(*_args):
                sending.set()
                if not finish_transport.wait(5):
                    raise AssertionError('transport release timed out')
                return {'success': True}

            def send():
                return send_one(config.notify.channels['tg'], title, body, dedupe_key=key,
                                topic='user_action', notify_settings=config.notify)

            def recover():
                with Store(Path(home)/'jobs.sqlite3') as recovery_store:
                    recovering.set()
                    rearm_account_actions(recovery_store, 'boss', SESSION_REASONS, space='测试空间')

            with patch('job_agent.notify._attempts', side_effect=transport) as sender, ThreadPoolExecutor(2) as workers:
                delivery = workers.submit(send)
                try:
                    self.assertTrue(sending.wait(5))
                    recovery = workers.submit(recover)
                    self.assertTrue(recovering.wait(5))
                    with self.assertRaises(TimeoutError):
                        recovery.result(timeout=.15)
                finally:
                    finish_transport.set()
                self.assertTrue(delivery.result(timeout=5)['success'])
                recovery.result(timeout=5)
                self.assertTrue(send().get('suppressed'))
                self.assertEqual(sender.call_count, 1)

    def test_stale_ops_snapshot_does_not_recreate_retired_outbox_row(self):
        from job_agent.user_action import SESSION_REASONS, rearm_account_actions

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            ops = Controller(store, config, home, github=Mock())
            finding = problem('boss', 'login_required', 'mcp/job_agent/monitor/poller.py', user=True)
            ops.discover(dict(problems=[finding], run_id='fixture-run'), time.time())
            selected = store.notifications(pending=True)
            self.assertEqual(len(selected), 1)
            rearm_account_actions(store, 'boss', SESSION_REASONS, space='测试空间')
            with patch.object(store, 'notifications', return_value=selected):
                drain(store, config)
            transport.assert_not_called()
            self.assertEqual(len(store.notifications()), 1)
            self.assertEqual(store.notifications()[0]['error'], 'account_action_recovered')

    def test_partial_recovery_retires_only_one_space_and_rearms_it(self):
        from job_agent.user_action import SESSION_REASONS, rearm_account_actions

        for recovered_space, unrelated_space in (('采集空间', '监听空间'), ('监听空间', '采集空间')):
            with self.subTest(space=recovered_space), TemporaryDirectory() as home, \
                    patch.dict(os.environ, JOB_AGENT_HOME=home), Store(Path(home)/'jobs.sqlite3') as store, \
                    patch('job_agent.notify.channel_identity', return_value='fixture'), \
                    patch('job_agent.notify._attempts', return_value={'success': False, 'error_code': 'transport'}):
                config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                    'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
                telegram_alert(config, 'boss', 'login_required', '采集空间')
                telegram_alert(config, 'boss', 'login_required', '监听空间')
                pending = {row['id']: row['body'] for row in store.notifications(pending=True)}
                recovered_id = next(key for key, body in pending.items() if recovered_space in body)
                unrelated_id = next(key for key, body in pending.items() if unrelated_space in body)

                rearm_account_actions(store, 'boss', SESSION_REASONS, space=recovered_space)
                self.assertEqual([row['id'] for row in store.notifications(pending=True)], [unrelated_id])
                retired = next(row for row in store.notifications() if row['id'] == recovered_id)
                self.assertEqual(retired['error'], 'account_action_recovered')

                telegram_alert(config, 'boss', 'login_expired', recovered_space)
                pending = store.notifications(pending=True)
                recurrence = next(row for row in pending if recovered_space in row['body'])
                self.assertNotEqual(recurrence['dedupe_key'], retired['dedupe_key'])
                self.assertEqual(len(pending), 2)

    def test_disabled_notifications_still_retire_after_verified_recovery(self):
        from job_agent.platforms.session import SessionResult
        from job_agent.service.safety import PlatformSafety

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': False, 'error_code': 'transport'}) as sender:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            safety = PlatformSafety(None, store, config,
                check=lambda *_args: SessionResult('boss', True, '', True, 'professional'))
            telegram_alert(config, 'boss', 'login_required')
            safety.pause('boss')
            monitor = Monitor(None, [], store, config)
            monitor.state = {}
            monitor._failure('zhilian', 'login', reason_code='login_required')
            self.assertEqual(len(store.notifications(pending=True)), 3)
            config.notify.enabled = False
            sender.reset_mock()
            self.assertTrue(safety.resume('boss')['resumed'])
            monitor._success('zhilian')
            sender.assert_not_called()
            self.assertEqual(store.notifications(pending=True), [])

            config.notify.enabled = True
            sender.return_value = {'success': True}
            telegram_alert(config, 'liepin', 'login_required')
            sender.assert_called_once()
            self.assertIn('猎聘', sender.call_args.args[2])

    def test_scope_confirmation_replaces_pending_unscoped_retry(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': False, 'error_code': 'transport'}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            ops = Controller(store, config, home, github=Mock())
            finding = problem('boss', 'login_required', 'mcp/job_agent/monitor/poller.py', user=True)
            ops.discover(dict(problems=[finding], run_id='fixture-run'), time.time())
            drain(store, config)
            outstanding = [entry for entry in store.notifications() if entry['status'] != 'sent']
            self.assertEqual({entry['kind'] for entry in outstanding}, {'ops', 'user'})

            transport.reset_mock()
            transport.return_value = {'success': True}
            telegram_alert(config, 'boss', 'login_required', '已确认的监听空间')
            drain(store, config)
            transport.assert_called_once()
            self.assertIn('已确认的监听空间', transport.call_args.args[2])
            obsolete = [entry for entry in store.notifications() if entry['error'] == 'account_action_scope_confirmed']
            self.assertEqual(len(obsolete), 2)
            self.assertTrue(all(entry['sent_at'] is None for entry in obsolete))

    def test_ops_retry_does_not_drain_the_same_user_row_twice(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': False, 'error_code': 'transport'}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            ops = Controller(store, config, home, github=Mock())
            finding = problem('boss', 'login_required', 'mcp/job_agent/monitor/poller.py', user=True)
            ops.discover(dict(problems=[finding], run_id='fixture-run'), time.time())
            drain(store, config)
            store.connection.execute('UPDATE notifications SET next_retry_at=NULL')
            self.assertEqual({entry['kind'] for entry in store.notifications(pending=True)}, {'ops', 'user'})

            transport.reset_mock()
            transport.return_value = {'success': True}
            drain(store, config)
            transport.assert_called_once()
            self.assertFalse(store.notifications(pending=True))

    def test_suppressed_action_does_not_record_delivery_evidence(self):
        from job_agent.observability import notify_once

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.send_one', return_value={'success': True, 'suppressed': True}) as send:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            self.assertTrue(notify_once(config, 'platform-action:retired', '标题', '正文',
                                        platform='boss', daily=True, topic='user_action'))
            self.assertFalse(store.alert_receipts())

            monitor = Monitor(None, [], store, config)
            monitor.state = {}
            monitor._failure('boss', 'login', reason_code='login_required')
            self.assertEqual(monitor.state['boss']['notified'], [])
            send.reset_mock()
            monitor._success('boss')
            send.assert_not_called()

    def test_monitor_retry_does_not_report_a_retired_observation_as_recurrence(self):
        from job_agent.browser.base import FakeBrowser
        from job_agent.platforms.session import SessionResult
        from job_agent.service.safety import PlatformSafety
        from test_monitor import Source

        class LoginRequired(RuntimeError):
            code = 'login_required'

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            browser, source = FakeBrowser(), Source('boss', error=LoginRequired())
            monitor = Monitor(browser, [source], store, config)
            monitor.poll_once()
            self.assertEqual(transport.call_count, 1)
            safety = PlatformSafety(browser, store, config, space_name=monitor.settings.task_space_name,
                check=lambda *_args: SessionResult('boss', True, '', True, 'professional'))
            self.assertTrue(safety.inspect('boss').ok)

            # The existing paused worker retries the recorded alert without opening the platform.
            self.assertEqual(monitor.poll_once()['platforms']['boss']['status'], 'login_paused')
            self.assertEqual(len(source.calls), 1)
            self.assertEqual(transport.call_count, 1)

            # A newly observed platform failure after that recovery is a real recurrence.
            Monitor(browser, [source], store, config).poll_once()
            self.assertEqual(len(source.calls), 2)
            self.assertEqual(transport.call_count, 2)

    def test_recovery_falls_back_to_active_unscoped_incident_after_a_prior_scoped_one(self):
        from job_agent.user_action import SESSION_REASONS, rearm_account_actions

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': False, 'error_code': 'transport'}):
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            name = '已确认的监听空间'
            telegram_alert(config, 'boss', 'login_required', name)
            rearm_account_actions(store, 'boss', SESSION_REASONS, space=name)
            ops = Controller(store, config, home, github=Mock())
            finding = problem('boss', 'login_required', 'mcp/job_agent/monitor/poller.py', user=True)
            ops.discover(dict(problems=[finding], run_id='unscoped-later'), time.time())
            [unscoped] = store.notifications(pending=True)
            self.assertIn('具体 Ego 空间尚未确认', unscoped['body'])

            rearm_account_actions(store, 'boss', SESSION_REASONS, space=name)
            self.assertEqual(store.notifications(pending=True), [])
            retired = next(row for row in store.notifications() if row['id'] == unscoped['id'])
            self.assertEqual(retired['error'], 'account_action_recovered')
            self.assertIsNone(retired['sent_at'])

    def test_scope_confirmation_waits_for_the_existing_generic_transport(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        from threading import Event

        from job_agent.notify import send_one
        from job_agent.user_action import account_action

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'):
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            key, title, body = account_action(config, store, 'boss', 'login_required', impact='模拟暂停')
            sending, release, confirming = Event(), Event(), Event()

            def transport(*_args):
                sending.set()
                if not release.wait(5):
                    raise AssertionError('transport release timed out')
                return {'success': True}

            def send():
                return send_one(config.notify.channels['tg'], title, body, dedupe_key=key,
                                topic='user_action', notify_settings=config.notify)

            def confirm_scope():
                with Store(Path(home)/'jobs.sqlite3') as other:
                    confirming.set()
                    return account_action(config, other, 'boss', 'login_required',
                                          impact='模拟暂停', space='已确认的监听空间')

            with patch('job_agent.notify._attempts', side_effect=transport) as sender, ThreadPoolExecutor(2) as workers:
                delivery = workers.submit(send)
                try:
                    self.assertTrue(sending.wait(5))
                    confirmation = workers.submit(confirm_scope)
                    self.assertTrue(confirming.wait(5))
                    with self.assertRaises(TimeoutError):
                        confirmation.result(timeout=.15)
                    # The confirming worker must not hold a DB write lock while
                    # it waits for the existing transport to finish.
                    store.connection.execute('PRAGMA busy_timeout=150')
                    with store.transaction():
                        self.assertTrue(store.latest_run('ops_account_recovery:boss'))
                finally:
                    release.set()
                self.assertTrue(delivery.result(timeout=5)['success'])
                self.assertIn('已确认的监听空间', confirmation.result(timeout=5)[2])
                self.assertTrue(send().get('suppressed'))
                sender.assert_called_once()

    def test_verified_watermark_respects_scope_and_observation_order(self):
        from job_agent.user_action import SESSION_REASONS, account_action, current_account_action, rearm_account_actions

        cases = (
            ('first successful check before delayed fault', None, (20,), '同一空间', 10, False, False),
            ('first real fault after success', None, (20,), '同一空间', 30, True, False),
            ('retry of older evidence after a later healthy check', 5, (10, 30), '同一空间', 20, False, False),
            ('equal evidence and verification timestamps', None, (20,), '同一空间', 20, False, False),
            ('old evidence from another space', None, (20,), '另一空间', 10, True, False),
            ('old evidence with unknown space', None, (20,), None, 10, True, False),
            ('older verification arrives after newer fault', 30, (20,), '同一空间', 30, True, True),
            ('prior-day retry is older than the latest active fault', 86430, (), '同一空间', 20, False, True),
            ('same observation retry keeps its active key', 86430, (), '同一空间', 86430, True, True),
            ('real recurrence after retiring earlier fault', 10, (20,), '同一空间', 30, True, False),
        )
        for scenario, first, successes, source, observed, expected, old_current in cases:
            with self.subTest(scenario=scenario), TemporaryDirectory() as home, \
                    Store(Path(home)/'jobs.sqlite3') as store:
                config = Settings()
                original = account_action(config, store, 'boss', 'login_required',
                                          impact='模拟暂停', space='同一空间', at=first) if first else None
                for verified in successes:
                    with patch('job_agent.user_action.time.time', return_value=verified):
                        rearm_account_actions(store, 'boss', SESSION_REASONS, space='同一空间')
                action = account_action(config, store, 'boss', 'login_required',
                                        impact='模拟暂停', space=source, at=observed)
                self.assertEqual(bool(action), expected)
                if original:
                    self.assertEqual(current_account_action(store, original[0]), old_current)

    def test_older_paused_monitor_retry_cannot_replace_a_newer_unscoped_alert(self):
        from job_agent.browser.base import FakeBrowser
        from test_monitor import Source

        class LoginRequired(RuntimeError):
            code = 'login_required'

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': False, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            browser, source = FakeBrowser(), Source('boss', error=LoginRequired())
            monitor = Monitor(browser, [source], store, config)
            monitor.poll_once()
            transport.assert_not_called()

            config.notify.enabled = True
            finding = problem('boss', 'login_required', 'mcp/job_agent/monitor/poller.py', user=True)
            controller = Controller(store, config, home, github=Mock())
            controller.discover({'problems': [finding], 'run_id': 'unscoped-pending'}, time.time())
            [generic] = store.notifications(pending=True)
            self.assertEqual(monitor.poll_once()['platforms']['boss']['status'], 'login_paused')
            self.assertEqual(len(source.calls), 1)
            transport.assert_not_called()
            self.assertEqual([row['id'] for row in store.notifications(pending=True)], [generic['id']])

            Monitor(browser, [source], store, config).poll_once()
            self.assertEqual(len(source.calls), 2)
            transport.assert_called_once()
            self.assertIn(monitor.settings.task_space_name, transport.call_args.args[2])
            retired = next(row for row in store.notifications() if row['id'] == generic['id'])
            self.assertEqual(retired['error'], 'account_action_scope_confirmed')
            self.assertIsNone(retired['sent_at'])

    def test_reconnect_sends_only_latest_day_of_pending_account_alerts(self):
        from job_agent.notify import send_one
        from job_agent.user_action import account_action

        for impact in ('旧观察', '最新观察'):
            with self.subTest(impact=impact), TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                    Store(Path(home)/'jobs.sqlite3') as store, \
                    patch('job_agent.notify.channel_identity', return_value='fixture'), \
                    patch('job_agent.notify._attempts', return_value={'success': False, 'error_code': 'transport'}) as transport:
                config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                    'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
                channel = config.notify.channels['tg']
                old = account_action(config, store, 'boss', 'login_required',
                                     impact='旧观察', space='同一空间', at=20)
                key, title, body = old
                self.assertFalse(send_one(channel, title, body, dedupe_key=key, keep_failed=True,
                                          notify_settings=config.notify, topic='user_action')['success'])
                [old_row] = store.notifications(pending=True)
                self.assertEqual(account_action(config, store, 'boss', 'login_required',
                                                impact='旧观察', space='同一空间', at=20), old)

                key, title, body = account_action(config, store, 'boss', 'login_required',
                                                  impact=impact, space='同一空间', at=86420)
                self.assertFalse(send_one(channel, title, body, dedupe_key=key, keep_failed=True,
                                          notify_settings=config.notify, topic='user_action', queue_only=True)['success'])

                transport.reset_mock()
                transport.return_value = {'success': True}
                self.assertTrue(send_one(channel, title, body, dedupe_key=key, keep_failed=True,
                                         notify_settings=config.notify, topic='user_action')['success'])
                transport.assert_called_once()
                self.assertIn(impact, transport.call_args.args[2])
                [sent] = [row for row in store.notifications() if row['sent_at']]
                self.assertTrue(sent['dedupe_key'].startswith('user:'+key+':'))
                self.assertFalse(store.notifications(pending=True))
                retired = next(row for row in store.notifications() if row['id'] == old_row['id'])
                self.assertEqual(retired['error'], 'account_action_suppressed')
                self.assertIsNone(retired['sent_at'])

    def test_safety_renders_new_copy_only_for_telegram_and_keeps_legacy_webhook(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                patch('job_agent.notify.send_one', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'channels': {
                'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'},
                'hook': {'type': 'webhook', 'enabled': True, 'url_env': 'TEST_WEBHOOK'},
            }})
            self.assertTrue(telegram_alert(config, 'liepin', 'account_type', '模拟空间'))
            calls = {call.args[0].type: call for call in transport.call_args_list}
            self.assertEqual(set(calls), {'telegram', 'webhook'})
            self.assertIn('需要你处理', calls['telegram'].args[1])
            self.assertEqual(calls['telegram'].kwargs['topic'], 'user_action')
            self.assertEqual(calls['webhook'].args[1], 'job-agent 平台检查')
            self.assertNotIn('dedupe_key', calls['webhook'].kwargs)

    def test_only_telegram_bypasses_generic_fetch_threshold_for_account_action(self):
        from job_agent.monitor import MonitorSettings

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.send_one', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'channels': {
                'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'},
                'hook': {'type': 'webhook', 'enabled': True, 'url_env': 'TEST_WEBHOOK'},
            }})
            monitor = Monitor(None, [], store, config, MonitorSettings(failure_threshold=2))
            monitor.state = {}
            monitor._failure('liepin', 'fetch', reason_code='account_type')
            transport.assert_called_once()
            self.assertEqual(transport.call_args.args[0].type, 'telegram')

            monitor._failure('liepin', 'fetch', reason_code='account_type')
            self.assertEqual(transport.call_count, 2)
            self.assertEqual(transport.call_args.args[0].type, 'webhook')
            self.assertEqual(transport.call_args.args[1], 'job-agent 监听告警')

    def test_monitor_persists_failure_when_account_alert_registration_fails(self):
        import sqlite3

        from job_agent.browser.base import FakeBrowser
        from test_monitor import Source

        class LoginRequired(RuntimeError):
            code = 'login_required'

        for error in (TimeoutError('fixture busy'), sqlite3.OperationalError('fixture projection write')):
            with self.subTest(error=type(error).__name__), TemporaryDirectory() as home, \
                    patch.dict(os.environ, JOB_AGENT_HOME=home), Store(Path(home)/'jobs.sqlite3') as store, \
                    patch('job_agent.notify.send_one', return_value={'success': True}) as transport:
                config = Settings(notify={'enabled': True, 'channels': {
                    'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'},
                    'hook': {'type': 'webhook', 'enabled': True, 'url_env': 'TEST_WEBHOOK'},
                }})
                blocked = Source('boss', error=LoginRequired())
                healthy = Source('liepin')
                monitor = Monitor(FakeBrowser(), [blocked, healthy], store, config)

                save_run = store.save_run
                def store_projection(kind, *args, **kwargs):
                    if kind == 'ops_account_recovery:boss':
                        raise error
                    return save_run(kind, *args, **kwargs)

                failure = (patch('job_agent.user_action._sender_lock', side_effect=error)
                           if isinstance(error, TimeoutError) else
                           patch.object(store, 'save_run', side_effect=store_projection))
                with failure:
                    result = monitor.poll_once()
                self.assertEqual(result['platforms']['boss']['status'], 'login_required')
                self.assertEqual(result['platforms']['liepin']['status'], 'ok')
                persisted = store.monitor_state()['boss']
                self.assertEqual(persisted['count'], 1)
                self.assertEqual(persisted['last_failure']['reason_code'], 'login_required')
                transport.assert_called_once()
                self.assertEqual(transport.call_args.args[0].type, 'webhook')

                transport.reset_mock()
                monitor.poll_once()
                self.assertEqual(len(blocked.calls), 1)
                transport.assert_called_once()
                self.assertEqual(transport.call_args.args[0].type, 'telegram')

    def test_safety_keeps_webhook_and_pause_when_telegram_registration_fails(self):
        import sqlite3

        from job_agent.platforms.session import SessionResult
        from job_agent.service.safety import PlatformSafety

        original_save = Store.save_run
        for error in (TimeoutError('fixture busy'), sqlite3.OperationalError('fixture projection write')):
            with self.subTest(error=type(error).__name__), TemporaryDirectory() as home, \
                    patch.dict(os.environ, JOB_AGENT_HOME=home), Store(Path(home)/'jobs.sqlite3') as store, \
                    patch('job_agent.notify.send_one', return_value={'success': True}) as transport:
                config = Settings(notify={'enabled': True, 'channels': {
                    'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'},
                    'hook': {'type': 'webhook', 'enabled': True, 'url_env': 'TEST_WEBHOOK'},
                }})
                safety = PlatformSafety(None, store, config,
                    check=lambda *_args: SessionResult('boss', False, 'risk_control'))

                def store_projection(db, kind, *args, **kwargs):
                    if kind == 'ops_account_recovery:boss':
                        raise error
                    return original_save(db, kind, *args, **kwargs)

                failure = (patch('job_agent.user_action._sender_lock', side_effect=error)
                           if isinstance(error, TimeoutError) else
                           patch.object(Store, 'save_run', new=store_projection))
                with failure:
                    self.assertFalse(safety.inspect('boss').ok)
                self.assertEqual(store.paused_platforms()['boss'], 'risk_control')
                self.assertIn('boss', safety.alert_failed)
                transport.assert_called_once()
                self.assertEqual(transport.call_args.args[0].type, 'webhook')
                self.assertEqual(transport.call_args.args[1], 'job-agent 平台检查')

    def test_monitor_core_state_store_failure_is_not_treated_as_an_alert_error(self):
        import sqlite3

        from job_agent.browser.base import FakeBrowser
        from test_monitor import Source

        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store:
            monitor = Monitor(FakeBrowser(), [Source('boss')], store, Settings())
            with patch.object(store, 'save_monitor_state', side_effect=sqlite3.OperationalError('fixture core write')):
                with self.assertRaisesRegex(sqlite3.OperationalError, 'fixture core write'):
                    monitor.poll_once()

    def test_ops_ledger_survives_account_registration_failure_and_retries_notice(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
                Store(Path(home)/'jobs.sqlite3') as store, \
                patch('job_agent.notify.channel_identity', return_value='fixture'), \
                patch('job_agent.notify._attempts', return_value={'success': True}) as transport:
            config = Settings(notify={'enabled': True, 'telegram_topics': ['user_action'],
                'channels': {'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'test'}}})
            at = time.time()
            finding = dict(problem('boss', 'login_required', 'mcp/job_agent/monitor/poller.py', user=True),
                           source_window='fixture-window', last_seen=at)
            controller = Controller(store, config, home, github=Mock())
            with patch('job_agent.user_action._sender_lock', side_effect=TimeoutError('fixture busy')):
                controller.discover(dict(problems=[finding], run_id='first'), at)
            self.assertFalse(store.notifications(pending=True))

            restarted = Controller(store, config, home, github=Mock())
            self.assertEqual(restarted.data['items'][finding['fingerprint']]['count'], 1)
            restarted.discover(dict(problems=[finding], run_id='later-ops-report'), at+1)
            drain(store, config)
            transport.assert_called_once()
            self.assertEqual(restarted.data['items'][finding['fingerprint']]['count'], 1)
