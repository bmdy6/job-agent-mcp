"""Offline contracts for stable reason codes and conservative effects."""
import ast
from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.base import BrowserError, FakeBrowser, PageTimeout
from job_agent.config.engine import EngineSettings
from job_agent.config.ops import Rules, reason_class
from job_agent.engine.adapters import FakeAdapter
from job_agent.engine.models import Job, Reason, Status
from job_agent.engine.preflight import FakePreflight
from job_agent.engine.queue import DeliveryEngine
from job_agent.engine.spaces import FakeTaskSpaces
from job_agent.platforms.session import check_session
from job_agent.store import SQLiteDeliveryStore


class ReasonPolicyTests(unittest.TestCase):
    def test_metadata_and_legacy_policies(self):
        from job_agent.runtime_policy import describe
        from job_agent.observability import NON_ALERT_CODES
        from job_agent.service.daily import NON_BLOCKING_COLLECTION_ERRORS
        rules = Rules()
        for reason in Reason:
            info = describe(reason.value, stage='delivery', platform='boss')
            self.assertTrue(info.known, reason)
            self.assertTrue(info.description)
            self.assertTrue(info.owner_action)
        for code in NON_ALERT_CODES:
            self.assertFalse(describe(code).alert)
        for code in NON_BLOCKING_COLLECTION_ERRORS:
            self.assertFalse(describe(code).blocks_collection)
            self.assertEqual(reason_class(rules, code), 'expected')
        for group in ('expected', 'actionable', 'user_required'):
            for code in getattr(rules, group):
                code = code.replace('*', 'test')
                self.assertEqual(describe(code).category, group, code)
        self.assertEqual(describe('application_confirmed_greeting_unknown').effect, 'partial')
        self.assertEqual(describe('receipt_unknown').effect, 'unknown')
        self.assertEqual(reason_class(Rules(expected=['custom_wait']), 'custom_wait'), 'expected')
        self.assertEqual(reason_class(Rules(), 'future_reason'), 'unknown')
        self.assertEqual(describe('daily_limit').owner, 'scheduler')
        self.assertEqual(describe('risk_control').owner, 'user')
        self.assertEqual(describe('config_error').owner, 'auto-ops')

    def test_unknown_persistence_stops_effects_even_with_relaxed_policy(self):
        with tempfile.TemporaryDirectory() as tmp, SQLiteDeliveryStore(Path(tmp)/'queue.sqlite3') as store:
            job = Job('boss', 'synthetic', 'https://example.invalid/job')
            store.add(job)
            store.connection.execute("UPDATE delivery_queue SET reason_code='future_reason'")
            self.assertEqual(store.records()[0].reason.value, 'future_reason')
            row = store.connection.execute('SELECT * FROM delivery_queue').fetchone()
            self.assertFalse(store.daily_rebindable(row, job, {}))
            adapter = FakeAdapter()
            cfg = EngineSettings(stop_on_unverified=False, platforms={'boss': dict(enabled=True, interval_seconds=0, greeting='Hello', greeting_max_length=20)})
            engine = DeliveryEngine(store, cfg, {'boss': adapter}, FakePreflight(), FakeTaskSpaces())
            engine.run()
            self.assertEqual(adapter.calls, [])
            self.assertEqual(store.records()[0].reason.value, 'future_reason')
            self.assertEqual(store.records()[0].status, Status.PENDING)

    def test_browser_failures_keep_code_and_safe_advice(self):
        from job_agent.runtime_policy import describe
        from job_agent.observability import error_details
        from job_agent.service.safety import telegram_alert
        from job_agent.config import Settings
        for code in ('page_timeout', 'connection_error', 'connection_timeout', 'ego_startup_failed', 'browser_click_target_recheck', 'future_browser_failure'):
            error = PageTimeout('untrusted upstream body') if code == 'page_timeout' else BrowserError('untrusted upstream body')
            error.code = code
            with patch.object(FakeBrowser, 'space', side_effect=error):
                result = check_session(FakeBrowser(), 'boss')
            self.assertEqual(result.reason, code)
            self.assertEqual(result.as_dict()['reason_info']['code'], code)
            self.assertNotIn('登录', describe(code).owner_action)
            self.assertNotIn('untrusted', str(error_details(error)))
            cfg = Settings()
            cfg.notify.enabled = True
            with patch('job_agent.observability.notify_once') as notify:
                telegram_alert(cfg, 'boss', code)
            text = notify.call_args.args[3]
            self.assertNotIn('登录', text)
            self.assertNotIn('风控', text)
        info = describe('future_reason', stage='delivery', platform='boss')
        self.assertFalse(info.known)
        self.assertFalse(info.allow_automatic_effects)
        self.assertEqual(info.owner, 'codex-deep')
        self.assertNotIn('secret body', str(asdict(describe('secret body'))))

    def test_leaf_dependencies(self):
        from job_agent import runtime_policy
        tree = ast.parse(Path(runtime_policy.__file__).read_text())
        imports = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        imports += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        self.assertEqual(set(imports), {'dataclasses', 'fnmatch', 'hashlib', 're'})

    def test_legacy_codes_roundtrip_and_partial_effects_are_not_resent(self):
        with tempfile.TemporaryDirectory() as tmp, SQLiteDeliveryStore(Path(tmp)/'queue.sqlite3') as store:
            for index, reason in enumerate(Reason):
                job = Job('boss', str(index), 'https://example.invalid/job/' + str(index))
                store.add(job)
                store.update(job, Status.UNVERIFIED, reason)
            self.assertEqual([r.reason for r in store.records()], list(Reason))
            adapter = FakeAdapter()
            cfg = EngineSettings(stop_on_unverified=False)
            engine = DeliveryEngine(store, cfg, {'boss': adapter}, FakePreflight(), FakeTaskSpaces())
            engine.run()
            self.assertEqual(adapter.calls, [])
            self.assertEqual([r.reason for r in store.records()], list(Reason))

    def test_monitor_unknown_goes_to_diagnosis_not_account_owner(self):
        from job_agent.ops.incidents import intake
        data = {'items': {}}
        finding = dict(platform='boss', reason_code='future_reason', count=3)
        item, _ = intake(data, finding, Rules(), 1, 'synthetic')
        self.assertEqual(item['owner'], 'codex-deep')
        self.assertNotEqual(item['phase'], 'ignored')

    def test_namespace_matches_do_not_authorize_unknown_effects_or_rebind(self):
        from job_agent.runtime_policy import describe
        for code in ('browser_future_unknown', 'summary_future', 'contacts_future'):
            self.assertEqual(describe(code).category, 'actionable')
            self.assertFalse(describe(code).known)
            self.assertEqual(reason_class(Rules(), code), 'unknown')
            self.assertEqual(describe(code).effect, 'unknown')
            self.assertEqual(describe(code).owner, 'codex-deep')
            with tempfile.TemporaryDirectory() as tmp, SQLiteDeliveryStore(Path(tmp)/'queue.sqlite3') as store:
                job = Job('boss', 'synthetic', 'https://example.invalid/job')
                store.add(job)
                store.connection.execute('UPDATE delivery_queue SET reason_code=?', (code,))
                row = store.connection.execute('SELECT * FROM delivery_queue').fetchone()
                self.assertFalse(store.daily_rebindable(row, job, {}))
                cfg = EngineSettings(stop_on_unverified=False, platforms={'boss': dict(enabled=True, greeting='Hello', greeting_max_length=20, interval_seconds=0)})
                token = store.create_batch([job], {'boss': 'Hello'}, '', cfg.model_dump())
                with self.assertRaisesRegex(ValueError, 'Unknown delivery reason'):
                    store.confirm_batch(token, config=cfg.model_dump(), daily=True)
                adapter = FakeAdapter()
                DeliveryEngine(store, cfg, {'boss': adapter}, FakePreflight(), FakeTaskSpaces()).run()
                self.assertEqual(adapter.calls, [])
                self.assertEqual(store.records()[0].reason.value, code)
        for code in ('browser_click_target_recheck', 'browser_waitForURL_page_operation', 'summary_field_missing:latestMsgId'):
            self.assertTrue(describe(code).known, code)
