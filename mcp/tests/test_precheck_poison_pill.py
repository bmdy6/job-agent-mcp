"""Dead pages get one retry, without weakening unknown-effect safety."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.browser.base import FakeBrowser, FakePage, FakeSpace, PageTimeout
from job_agent.config import Settings
from job_agent.engine.models import Job, Status, Reason
from job_agent.platforms.availability import JobUnavailable
from job_agent.platforms.zhilian import pages
from job_agent.platforms.zhilian.apply import ZhilianAdapter
from job_agent.service.daily import daily_once
from job_agent.store import SQLiteDeliveryStore


class PoisonPillTests(unittest.TestCase):
    def test_redirect_is_unavailable_but_guards_and_input_validation_win(self):
        job = Job('zhilian', '123', 'https://www.zhaopin.com/jobdetail/123.html')
        for state, expected in [({}, JobUnavailable), ({'login_required': True}, pages.LoginRequired),
                                ({'risk': True}, pages.RiskControl)]:
            with self.subTest(state=state):
                page = FakePage('owned', {'zhilian.state': state})
                page.goto = lambda url, **kw: setattr(page, '_url', 'https://www.zhaopin.com/')
                adapter = ZhilianAdapter(FakeBrowser({'test': FakeSpace('test', pages=[page])}), {})
                with self.assertRaises(ValueError):
                    adapter.open_job(Job('zhilian', '123', 'https://www.zhaopin.com/'), 'test')
                with self.assertRaises(expected):
                    adapter.open_job(job, 'test')
                self.assertTrue(page.closed)
                self.assertFalse(adapter.attempted)
                self.assertFalse(any(a[0] in {'click', 'fill', 'press', 'wait_for'} for a in page.actions))

    def test_redirect_settles_as_skipped_in_engine(self):
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.engine.preflight import FakePreflight
        from job_agent.engine.spaces import FakeTaskSpaces
        with tempfile.TemporaryDirectory() as tmp, SQLiteDeliveryStore(Path(tmp) / 'jobs.sqlite3') as db:
            job = Job('zhilian', '123', 'https://www.zhaopin.com/jobdetail/123.html')
            db.add(job)
            page = FakePage('owned', {'zhilian.state': {}})
            page.goto = lambda url, **kw: setattr(page, '_url', 'https://www.zhaopin.com/')
            adapter = ZhilianAdapter(FakeBrowser({'test': FakeSpace('test', pages=[page])}), {})
            cfg = Settings().engine
            engine = DeliveryEngine(db, cfg, {'zhilian': adapter}, FakePreflight(), FakeTaskSpaces())
            engine._deliver(job, cfg.platforms['zhilian'], 'test')
            record = db.records()[0]
            self.assertEqual((record.status, record.reason), (Status.SKIPPED, Reason.JOB_UNAVAILABLE))
            self.assertIsNone(record.attempted_at)

    def test_retry_cap_preserves_safety_states(self):
        cfg = Settings().engine
        cfg.platforms['zhilian'].greeting_max_length = 500
        cfg.platforms['zhilian'].enabled = True
        for status, reason in [(Status.UNVERIFIED, Reason.EFFECT_ERROR),
                               (Status.FAILED, Reason.RISK_CONTROL),
                               (Status.FAILED, Reason.LOGIN_REQUIRED)]:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                with SQLiteDeliveryStore(Path(tmp) / 'jobs.sqlite3') as db:
                    job = Job('zhilian', '123', 'https://www.zhaopin.com/jobdetail/123.html')
                    db.add(job)
                    for _ in range(2):
                        db.update(job, Status.FAILED, Reason.PRECHECK_ERROR)
                    db.update(job, status, reason)
                    # Exhaustion never rewrites an unknown result or a platform stop.
                    db.daily_candidates(cfg, cutoff=db.identity(job)['id'])
                    self.assertEqual((db.records()[0].status, db.records()[0].reason), (status, reason))

    def test_two_precheck_timeouts_stop_daily_and_survive_restart(self):
        cfg = Settings(daily={'enabled': True, 'deliver_enabled': True},
                       followup={'enabled': False}, notify={'enabled': False},
                       engine={'backend': 'own', 'dry_run': False, 'live_send_enabled': True,
                               'platforms': {'zhilian': {'enabled': True, 'greeting': '您好',
                                                         'greeting_max_length': 10, 'daily_limit': 10, 'interval_seconds': 0}}})
        calls = []
        def confirm(db, config, token, **kw):
            from job_agent.engine.queue import DeliveryEngine
            from job_agent.engine.preflight import FakePreflight
            from job_agent.engine.spaces import FakeTaskSpaces
            db.confirm_batch(token, config=config.engine.model_dump(), daily=True)
            db.prepare_run(config.engine.model_dump(), batch_token=token)
            adapter = ZhilianAdapter(None, {})
            engine = DeliveryEngine(db, config.engine, {'zhilian': adapter}, FakePreflight(), FakeTaskSpaces())
            with patch.object(adapter, 'open_job', side_effect=PageTimeout('job.availability: page_timeout')):
                for job in db.execution_jobs(token):
                    calls.append(job.job_id)
                    engine._deliver(job, config.engine.platforms['zhilian'], 'test')
            db.complete_batch(token)
            return ''
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp):
            with SQLiteDeliveryStore(Path(tmp) / 'jobs.sqlite3', dry_run=False) as db:
                jid = db.upsert_job(platform='zhilian', platform_job_id='123',
                                    url='https://www.zhaopin.com/jobdetail/123.html', company='甲', title='AI工程师')
            results = [daily_once(config=cfg, collect_fn=lambda: {'platforms': {}}, confirm_fn=confirm)
                       for _ in range(4)]
            self.assertEqual(results[0]['reason_code'], 'delivery_pending')
            self.assertEqual(results[1]['status'], 'completed')
            self.assertEqual(results[1]['reason_code'], 'ok')
            self.assertEqual(calls, ['123', '123'])
            with SQLiteDeliveryStore(Path(tmp) / 'jobs.sqlite3', dry_run=False) as db:
                self.assertEqual(db.daily_candidates(cfg.engine, cutoff=jid), [])
                record = db.records()[0]
                self.assertEqual((record.status, record.reason), (Status.FAILED, Reason.PRECHECK_ERROR))
                row = db.connection.execute('SELECT * FROM delivery_queue WHERE job_id=?', (jid,)).fetchone()
                self.assertFalse(db.daily_rebindable(row, record.job, cfg.engine.model_dump()))
                self.assertIsNone(record.attempted_at)
