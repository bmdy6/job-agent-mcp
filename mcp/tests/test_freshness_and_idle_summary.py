"""Bound stale-page retries and keep periodic idle rounds quiet."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.engine.models import Status, Reason
from job_agent.service.daily import daily_once
from job_agent.store import SQLiteDeliveryStore


class FreshnessAndIdleSummaryTests(unittest.TestCase):
    def config(self):
        return Settings(daily={'enabled': True, 'deliver_enabled': True},
            followup={'enabled': False}, notify={'enabled': False},
            engine={'backend': 'own', 'dry_run': False, 'live_send_enabled': True,
                'platforms': {'zhilian': {'enabled': True, 'greeting': '您好',
                    'greeting_max_length': 10, 'daily_limit': 10, 'interval_seconds': 0}}})

    def test_two_unknown_checks_finish_daily_and_survive_restart(self):
        from job_agent.engine.freshness import check
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.engine.preflight import FakePreflight
        from job_agent.engine.spaces import FakeTaskSpaces
        from job_agent.platforms.zhilian.apply import ZhilianAdapter
        from job_agent.browser.base import PageTimeout
        cfg = self.config()
        calls = []
        def confirm(db, config, token, **kw):
            db.confirm_batch(token, config=config.engine.model_dump(), daily=True)
            db.prepare_run(config.engine.model_dump(), batch_token=token)
            adapter = ZhilianAdapter(None, {})
            engine = DeliveryEngine(db, config.engine, {'zhilian': adapter}, FakePreflight(), FakeTaskSpaces())
            engine._inactive_platforms = set()
            with patch.object(adapter, 'open_job', side_effect=PageTimeout('readiness timeout')):
                for job in db.execution_jobs(token):
                    calls.append(job.job_id)
                    self.assertFalse(check(engine, job, 'test'))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp), \
             patch('job_agent.service.daily.send_summary', return_value=[]) as notify:
            with SQLiteDeliveryStore(Path(tmp)/'jobs.sqlite3', dry_run=False) as db:
                jid = db.upsert_job(platform='zhilian', platform_job_id='123',
                    url='https://www.zhaopin.com/jobdetail/123.html', company='甲', title='AI工程师',
                    collected_at='2020-01-01T00:00:00+00:00')
            results = [daily_once(config=cfg, collect_fn=lambda: {'platforms': {}}, confirm_fn=confirm)
                       for _ in range(4)]
            self.assertEqual(results[0]['reason_code'], 'delivery_pending')
            self.assertEqual(results[1]['status'], 'completed')
            self.assertEqual(results[1]['reason_code'], 'ok')
            self.assertEqual(calls, ['123', '123'])
            summaries = [c for c in notify.call_args_list if c.kwargs.get('topic') == 'delivery']
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0].args[1]['status'], 'completed')
            with SQLiteDeliveryStore(Path(tmp)/'jobs.sqlite3', dry_run=False) as db:
                self.assertEqual(db.daily_candidates(cfg.engine, cutoff=jid), [])
                record = db.records()[0]
                self.assertEqual((record.status, record.reason), (Status.PENDING, Reason.FRESHNESS_UNKNOWN))
                self.assertIsNone(record.attempted_at)
                row = db.connection.execute('SELECT * FROM delivery_queue WHERE job_id=?', (jid,)).fetchone()
                self.assertFalse(db.daily_rebindable(row, record.job, cfg.engine.model_dump()))

    def test_summary_policy(self):
        from copy import deepcopy
        from datetime import datetime
        from job_agent.service.daily import should_notify_delivery
        previous = dict(started_at=datetime.now().astimezone().isoformat(), status='deferred',
            delivery={'zhilian': {'pending': 16, 'stop_reason': 'unverified_cooldown'}}, errors=[])
        idle = deepcopy(previous)
        self.assertFalse(should_notify_delivery(idle, previous))
        for action in ('sent', 'failed', 'unverified', 'skipped'):
            report = deepcopy(idle)
            report['delivery']['zhilian'][action] = 1
            self.assertTrue(should_notify_delivery(report, previous), action)
        for changes in ({'errors': [{'error': 'timeout'}]}, {'status': 'completed'}, {'error': 'TimeoutError'}):
            self.assertTrue(should_notify_delivery({**idle, **changes}, previous), changes)
        changed = deepcopy(idle)
        changed['delivery']['zhilian']['stop_reason'] = 'risk_control_paused'
        self.assertTrue(should_notify_delivery(changed, previous))
        changed = deepcopy(idle)
        changed['collection'] = {'platforms': {'zhilian': {'error': 'page_timeout'}}}
        self.assertTrue(should_notify_delivery(changed, previous))
        self.assertFalse(should_notify_delivery(changed, changed))
        self.assertFalse(should_notify_delivery({'status': 'deferred', 'delivery': {}}, {}))

    def test_periodic_idle_summary_is_not_sent_again(self):
        cfg = self.config()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp), \
             patch('job_agent.service.daily.send_summary', return_value=[]) as notify:
            collect = lambda: {'platforms': {'zhilian': {'error': 'platform_busy'}}}
            first = daily_once(config=cfg, collect_fn=collect)
            second = daily_once(config=cfg, collect_fn=collect)
            self.assertEqual(first['status'], 'deferred')
            self.assertEqual(second['status'], 'deferred')
            summaries = [c for c in notify.call_args_list if c.kwargs.get('topic') == 'delivery']
            self.assertEqual(len(summaries), 1)

    def test_completed_summary_only_notifies_for_first_run_or_changes(self):
        from datetime import datetime, timedelta
        from job_agent.service.daily import should_notify_delivery

        today = datetime.now().astimezone()
        idle = dict(status='completed', started_at=today.isoformat(), delivery={'boss': {}})
        self.assertFalse(should_notify_delivery(idle, idle))
        self.assertTrue(should_notify_delivery(idle, {}))
        self.assertTrue(should_notify_delivery(idle, dict(idle, started_at=(today - timedelta(days=1)).isoformat())))
        self.assertTrue(should_notify_delivery(idle, dict(idle, status='deferred')))
        for action in ('sent', 'failed', 'unverified', 'skipped'):
            with self.subTest(action=action):
                self.assertTrue(should_notify_delivery(dict(idle, delivery={'boss': {action: 1}}), idle))
        for change in ({'error': 'TimeoutError'}, {'errors': [{'error': 'timeout'}]},
                       {'delivery': {'boss': {'stop_reason': 'hourly_limit'}}},
                       {'delivery': {'boss': {'resume_block_reason': 'resume_flow_unverified'}}},
                       {'collection': {'platforms': {'boss': {'error': 'page_timeout'}}}}):
            with self.subTest(change=change):
                changed = idle | change
                self.assertTrue(should_notify_delivery(changed, idle))
                is_error = bool(change.keys() & {'error', 'errors'})
                self.assertEqual(should_notify_delivery(idle, changed), not is_error)
                self.assertEqual(should_notify_delivery(changed, changed), is_error)

    def test_continuous_completed_empty_round_sends_once(self):
        cfg = self.config()
        cfg.daily.continuous = True
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_AGENT_HOME=tmp), \
             patch('job_agent.service.daily.send_summary', return_value=[]) as notify:
            for _ in range(2):
                result = daily_once(config=cfg, collect_fn=lambda: {'platforms': {}})
                self.assertEqual(result['status'], 'completed')
            summaries = [call for call in notify.call_args_list if call.kwargs.get('topic') == 'delivery']
            self.assertEqual(len(summaries), 1)
