"""Daily stage ordering is local to each platform; no browser or network effects."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.engine.models import Reason, Status
from job_agent.service.daily import daily_once
from job_agent.store import SQLiteDeliveryStore


class PerPlatformStageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Settings(
            daily={'enabled': True, 'collect_enabled': True, 'deliver_enabled': True},
            engine={'backend': 'own', 'dry_run': False, 'live_send_enabled': True,
                    'platforms': {p: {'enabled': True, 'greeting': '您好',
                                      'greeting_max_length': 10, 'daily_limit': 20,
                                      'interval_seconds': 0} for p in ('boss', '51job')}})
        self.cfg.notify.enabled = False
        self.cfg.followup.enabled = False
        self.db = SQLiteDeliveryStore(self.home/'jobs.sqlite3', dry_run=False)
        self.addCleanup(self.db.close)
        # Resume readiness and recovery are outside this queue-ordering test.
        for target, value in (
            ('job_agent.service.daily.resume_block_reason', None),
            ('job_agent.service.safety.try_auto_resume_paused_platforms', {}),
        ):
            mock = patch(target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def job(self, platform, key):
        return self.db.upsert_job(platform=platform, platform_job_id=key,
                                  url='https://example.test/'+key, company=key, title='AI工程师')

    def run_round(self, pending_platform, healthy_platform=None):
        old = self.job(pending_platform, 'old')
        new_ids = {}
        attempted = []

        def collect():
            new_ids['pending'] = self.job(pending_platform, 'pending-new')
            if healthy_platform:
                new_ids['healthy'] = self.job(healthy_platform, 'healthy-new')
            return {'platforms': {}, 'failed': 0}

        def confirm(store, cfg, token, **kwargs):
            store.confirm_batch(token, config=cfg.engine.model_dump(), daily=True)
            store.prepare_run(cfg.engine.model_dump(), batch_token=token)
            for job in store.execution_jobs(token):
                jid = store.identity(job)['id']
                attempted.append(jid)
                if jid == old:
                    store.update(job, Status.PENDING, Reason.HOURLY_LIMIT)
                else:
                    store.update(job, Status.SENT, Reason.NONE)
            if all(store.identity(job)['id'] != old for job in store.execution_jobs(token)):
                store.complete_batch(token)

        result = daily_once(config=self.cfg, collect_fn=collect, confirm_fn=confirm)
        self.assertFalse(result.get('errors'), result.get('errors'))
        self.assertEqual(result['old_cutoff_id'], old)
        self.assertGreater(new_ids['pending'], old)
        self.assertIn(old, result['selected'])
        self.assertNotIn(new_ids['pending'], result['selected'])
        self.assertNotIn(new_ids['pending'], attempted)
        pending = self.db.connection.execute(
            'SELECT status,reason_code FROM delivery_queue WHERE job_id=?', (old,)).fetchone()
        self.assertEqual(tuple(pending), ('pending', 'hourly_limit'))
        return result, new_ids, attempted

    def test_collection_only_failure_does_not_send_delivery_alert(self):
        from job_agent.service.daily import should_notify_delivery
        self.job('boss', 'weekend-saved')
        self.cfg.engine.weekend_daily_limit = 0
        self.cfg.notify.delivery_summary = True
        with patch('job_agent.config.calendar.weekday', return_value='sun'), \
             patch('job_agent.service.daily.send_summary', return_value=[]) as send:
            result = daily_once(config=self.cfg, collect_fn=lambda: {
                'platforms': {'boss': {'error': 'page_timeout'}}, 'failed': 1})
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['selected'], [])
        self.assertFalse(result.get('errors'))
        self.assertFalse(should_notify_delivery(result, {}))
        self.assertFalse(any(call.kwargs.get('topic') == 'delivery' for call in send.call_args_list))

    def test_outside_hours_collection_is_normal_cutoff(self):
        result = daily_once(config=self.cfg, collect_fn=lambda: {
            'platforms': {'boss': {'error': 'outside_hours'}}, 'failed': 1})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['reason_code'], 'ok')

    def test_detail_degradation_surfaces_without_failing_the_daily_run(self):
        self.cfg.daily.deliver_enabled = False
        stats = {'pages': 1, 'detail_degraded': True, 'detail_timeouts': 3,
                 'detail_abort_reason': 'consecutive_detail_errors'}
        with patch('job_agent.service.daily.send_summary', return_value=[]) as send:
            result = daily_once(config=self.cfg, collect_fn=lambda: {
                'platforms': {'boss': stats, '51job': {'detail_timeouts': 1, 'details': 2}}, 'failed': 0})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['reason_code'], 'collection_detail_degraded')
        self.assertTrue(result['collection_complete'])
        self.assertEqual(result['summary']['boss']['collection_status'], 'detail_degraded')
        self.assertTrue(result['summary']['boss']['detail_degraded'])
        self.assertEqual(result['summary']['boss']['detail_timeouts'], 3)
        self.assertEqual(result['summary']['51job']['collection_status'], 'completed')
        self.assertEqual(result['summary']['51job']['detail_timeouts'], 1)
        message = send.call_args.args[4]
        for detail in ('详情连续失败', '详情超时 3 次', '详情超时 1 次'):
            self.assertIn(detail, message)

    def test_pending_old_does_not_block_other_platform_new(self):
        result, ids, attempted = self.run_round('51job', 'boss')
        self.assertGreater(ids['healthy'], result['old_cutoff_id'])
        self.assertIn(ids['healthy'], result['selected'])
        self.assertIn(ids['healthy'], attempted)
        self.assertEqual(result['delivery']['boss']['sent'], 1)
        status = self.db.connection.execute(
            'SELECT status FROM delivery_queue WHERE job_id=?', (ids['healthy'],)).fetchone()[0]
        self.assertEqual(status, 'sent')

    def test_pending_old_blocks_own_platform_new(self):
        result, _, attempted = self.run_round('boss')
        self.assertEqual(attempted, [result['old_cutoff_id']])
        self.assertEqual(result['delivery']['boss']['sent'], 0)


if __name__ == '__main__':
    unittest.main()
