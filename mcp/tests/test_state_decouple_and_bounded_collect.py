"""Primary application receipts settle delivery; collection caps settle a cycle."""
import os
import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from unittest.mock import patch

from job_agent.browser.base import BrowserError, FakeBrowser
from job_agent.collect.runner import Collector
from job_agent.config import Settings
from job_agent.engine.adapters import FakeAdapter
from job_agent.engine.models import Job, Reason, Status
from job_agent.engine.preflight import FakePreflight
from job_agent.engine.queue import DeliveryEngine
from job_agent.engine.spaces import FakeTaskSpaces
from job_agent.service.daily import daily_once
from job_agent.platforms.base import JobListing
from job_agent.store import SQLiteDeliveryStore, Store
from job_agent.store.reporting import receipt_counts
from job_agent.service.resume_status import resume_status
from job_agent.store.collection import CollectionRepository
from test_collect import Source


class StateAndCollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def delivery(self, platform, *, receipt=True):
        store = SQLiteDeliveryStore(self.home/'queue.sqlite3')
        self.addCleanup(store.close)
        cfg = Settings(engine={'stop_on_unverified': True, 'platforms': {platform: {
            'enabled': True, 'greeting': 'hello', 'greeting_max_length': 100, 'interval_seconds': 0, 'daily_limit': 10}}})
        adapter = FakeAdapter(receipt=receipt)
        engine = DeliveryEngine(store, cfg.engine, {platform: adapter}, FakePreflight(),
                                FakeTaskSpaces(), clock=lambda: 1800000000, sleep=lambda _: None)
        engine.enqueue([Job(platform, str(i), f'https://example.test/{i}') for i in range(2)])
        return store, adapter, engine

    def test_confirmed_application_with_unknown_greeting_is_sent(self):
        store, adapter, engine = self.delivery('zhilian', receipt=False)
        adapter.application_receipt_at = '2026-12-02T10:00:00+08:00'
        engine.run()
        engine.run()
        self.assertEqual([(r.status, r.reason) for r in store.records()],
                         [(Status.SENT, Reason.APPLICATION_CONFIRMED)] * 2)
        self.assertEqual(adapter.calls.count('send_greeting'), 2)
        self.assertIn('原站申请时间', store.records()[0].error_detail)

    def test_confirmed_application_with_unknown_attachment_is_sent(self):
        store, adapter, engine = self.delivery('51job')
        error = BrowserError('Application proven; attachment unknown')
        error.code = Reason.APPLICATION_ATTACHMENT_UNKNOWN.value
        with patch.object(adapter, 'send_greeting', side_effect=[error, None]) as send:
            engine.run()
            engine.run()
        self.assertEqual(send.call_count, 2)
        self.assertEqual([r.status for r in store.records()], [Status.SENT] * 2)
        self.assertEqual(store.records()[0].reason, Reason.APPLICATION_ATTACHMENT_UNKNOWN)
        from job_agent.service.deliver import summary
        text = summary(store.records(), dry_run=False)
        self.assertIn('附件未确认', text)
        self.assertNotIn('指定附件回执已确认', text)

    def test_secondary_failure_after_application_receipt_is_sent(self):
        store, adapter, engine = self.delivery('zhilian')
        adapter.application_receipt_at = '2026-12-02T10:00:00+08:00'
        engine.settings.platforms['zhilian'].attachment_name = 'resume'
        adapter.attachment = False
        engine.run()
        self.assertEqual([(r.status, r.reason) for r in store.records()],
                         [(Status.SENT, Reason.APPLICATION_ATTACHMENT_UNKNOWN)] * 2)

    def test_greeting_exception_after_application_receipt_is_sent(self):
        store, adapter, engine = self.delivery('zhilian')
        adapter.application_receipt_at = '2026-12-02T10:00:00+08:00'
        with patch.object(adapter, 'confirm_receipt', side_effect=BrowserError('Secondary read failed')):
            engine.run()
        self.assertEqual([(r.status, r.reason) for r in store.records()],
                         [(Status.SENT, Reason.APPLICATION_CONFIRMED)] * 2)

    def test_unknown_apply_outcome_still_stops_batch(self):
        for reason in (Reason.EFFECT_ERROR, Reason.RECEIPT_UNKNOWN, Reason.RISK_CONTROL):
            with self.subTest(reason=reason):
                # Separate databases keep each safety case independent.
                self.home = self.home/reason.value
                self.home.mkdir()
                store, adapter, engine = self.delivery('boss', receipt=False)
                error = BrowserError('Unknown application outcome')
                error.code = reason.value
                with patch.object(adapter, 'send_greeting', side_effect=error if reason != Reason.RECEIPT_UNKNOWN else None) as send:
                    engine.run()
                    engine.run()
                self.assertEqual(send.call_count, 1)
                self.assertEqual((store.records()[0].status, store.records()[0].reason),
                                 (Status.UNVERIFIED, reason))
                self.assertEqual(store.records()[1].status, Status.PENDING)

    def test_sent_partial_receipts_do_not_claim_secondary_success(self):
        with Store(self.home/'jobs.sqlite3') as store:
            for platform, reason in (('zhilian', Reason.APPLICATION_CONFIRMED),
                                     ('51job', Reason.APPLICATION_ATTACHMENT_UNKNOWN)):
                jid = store.upsert_job(platform=platform, platform_job_id='one', url='https://example.test/one')
                store.record_delivery(jid, status='sent', kind='attempt', reason_code=reason.value,
                                      attachment_name='resume', greeting='hello',
                                      created_at='2026-12-02T02:00:00Z')
            counts = receipt_counts(store.connection, datetime(2026, 12, 2, 12, tzinfo=ZoneInfo('Asia/Shanghai')))
            for platform in ('zhilian', '51job'):
                self.assertEqual(counts[platform]['application_confirmed'], 1)
                for key in ('complete_receipts', 'greeting_confirmed', 'attachment_confirmed'):
                    self.assertEqual(counts[platform][key], 0)
        report = resume_status(database=self.home/'jobs.sqlite3', include_jobs=True)
        self.assertEqual(report['items'][0]['receipt_status'], 'application_only')

    def test_risk_control_is_protected_even_after_application_receipt(self):
        store, adapter, engine = self.delivery('zhilian')
        adapter.application_receipt_at = '2026-12-02T10:00:00+08:00'
        error = BrowserError('Risk control')
        error.code = 'risk_control'
        with patch.object(adapter, 'send_greeting', side_effect=error):
            engine.run()
        self.assertEqual((store.records()[0].status, store.records()[0].reason),
                         (Status.UNVERIFIED, Reason.RISK_CONTROL))
        self.assertEqual(store.records()[1].status, Status.PENDING)

    def test_collection_errors_still_require_retry_or_block_delivery(self):
        cfg = Settings(daily={'enabled': True}, followup={'enabled': False}, notify={'enabled': False})
        for error in ('browser_error', 'platform_busy', 'risk_control', 'login_required'):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp):
                result = daily_once(config=cfg, collect_fn=lambda: {
                    'platforms': {'boss': {'pages': 1, 'budget_exhausted': True, 'error': error}}, 'failed': 1})
                self.assertFalse(result['collection_complete'])
                if error == 'browser_error':
                    self.assertEqual(result['status'], 'failed')
                elif error == 'platform_busy':
                    self.assertEqual(result['status'], 'deferred')

    def test_bounded_collection_hands_off_to_delivery_and_completes(self):
        for cap in ('pages', 'details', 'time'):
            with self.subTest(cap=cap), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp):
                cfg = Settings(daily={'enabled': True, 'deliver_enabled': True}, followup={'enabled': False}, notify={'enabled': False},
                    engine={'backend': 'own', 'dry_run': False, 'live_send_enabled': True,
                            'platforms': {'boss': {'enabled': True, 'greeting': 'hello', 'greeting_max_length': 100, 'daily_limit': 10, 'interval_seconds': 0}}},
                    collect={'keywords': ['AI'], 'cities': ['苏州'], 'details_per_page': 1,
                             'platform_timeout_seconds': 600, 'interval_seconds': [45, 120],
                             'platforms': {'boss': {'enabled': True, 'daily_page_limit': 1000 if cap == 'time' else 1}}})
                clock = [1800000000.0]
                source = Source()
                def collect():
                    with SQLiteDeliveryStore(Path(tmp)/'jobs.sqlite3', dry_run=False) as store:
                        return Collector(FakeBrowser(), [source], CollectionRepository(store), cfg.collect,
                            clock=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0]+seconds), seed=1).run()
                delivered = []
                def confirm(store, config, token, **kwargs):
                    store.confirm_batch(token, config=config.engine.model_dump(), daily=True)
                    store.prepare_run(config.engine.model_dump(), batch_token=token)
                    for job in store.execution_jobs(token):
                        delivered.append(job)
                        store.update(job, Status.UNVERIFIED, Reason.INTERRUPTED, clock[0])
                        store.update(job, Status.SENT, Reason.NONE)
                    store.complete_batch(token)
                    return ''
                if cap == 'time':
                    cfg.collect.details_per_page = 30
                    source.search = lambda *_: [JobListing('boss', str(i), f'https://example.test/{i}',
                        '公司', 'AI工程师', salary='10-20K') for i in range(30)]
                cfg.collect.fetch_jd = cap != 'pages'
                result = daily_once(config=cfg, collect_fn=collect, confirm_fn=confirm)
                stats = result['collection']['platforms']['boss']
                if cap == 'time':
                    self.assertTrue(stats['budget_exhausted'])
                    self.assertLess(stats['details'], stats['details_selected'])
                else:
                    self.assertTrue(stats['limited'])
                    self.assertEqual(stats['details'], int(cap == 'details'))
                self.assertTrue(delivered)
                self.assertTrue(result['collection_complete'])
                self.assertEqual((result['status'], result['reason_code']), ('completed', 'ok'))
