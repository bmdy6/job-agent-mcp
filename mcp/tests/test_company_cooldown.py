"""Company cooldown regressions against isolated SQLite; no platform access."""
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.config.cooldown import CooldownSettings
from job_agent.engine.adapters import FakeAdapter
from job_agent.engine.cooldown import duplicate, normalize
from job_agent.engine.models import Job, Reason, Status
from job_agent.service.deliver import confirm
from job_agent.store import SQLiteDeliveryStore


class CompanyCooldownTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        self.db = SQLiteDeliveryStore(self.home/'dry.sqlite3')
        self.addCleanup(self.db.close)
        self.cfg = Settings(engine={'platforms': {
            p: {'enabled': True, 'greeting': '您好', 'greeting_max_length': 20,
                'daily_limit': 100, 'interval_seconds': 0} for p in ('boss', '51job')}})
        self.now = 1800000000

    def job(self, key, *, platform='boss', company='苏州示例软件技术有限公司', title='后端工程师'):
        jid = self.db.upsert_job(platform=platform, platform_job_id=key,
            url='https://example.test/'+platform+'/'+key, company=company, title=title)
        return jid, Job(platform, key, self.db.get_job(jid)['url'])

    def stamp(self, days):
        return datetime.fromtimestamp(self.now-days*86400, timezone.utc).isoformat()

    def selected(self, exclusions=None):
        return {r['id'] for r in self.db.daily_candidates(self.cfg.engine, cutoff=999,
            clock=self.now, planning_exclusions=exclusions)}

    def test_sent_other_role_blocks_ten_days_later_across_platforms_without_hr(self):
        old, _ = self.job('old')
        new, job = self.job('new', platform='51job', title='AI Agent平台工程师')
        self.db.record_delivery(old, status='sent', created_at=self.stamp(10))
        self.assertTrue(self.db.duplicate_for(job, self.cfg.engine.cooldown, self.now))
        excluded = {}
        self.assertNotIn(new, self.selected(excluded))
        self.assertEqual(excluded['51job']['company_cooldown'], 1)

    def test_confirmed_application_unknown_receipts_freeze_identity_and_block(self):
        for reason in ('application_confirmed_greeting_unknown', 'application_confirmed_attachment_unknown'):
            with self.subTest(reason=reason):
                old, _ = self.job(reason, company='示例'+reason+'有限公司')
                new, job = self.job(reason+'new', platform='51job',
                    company='示例'+reason, title='另一个岗位')
                event = self.db.record_delivery(old, status='unverified', reason_code=reason,
                    created_at=self.stamp(10))
                self.assertIsNotNone(self.db.connection.execute(
                    'SELECT 1 FROM delivery_identities WHERE delivery_id=?', (event,)).fetchone())
                self.db.connection.execute("UPDATE jobs SET company='已更名' WHERE id=?", (old,))
                self.assertTrue(self.db.duplicate_for(job, self.cfg.engine.cooldown, self.now))
                self.assertNotIn(new, self.selected())

    def test_legacy_confirmed_history_without_frozen_identity_or_queue(self):
        old, _ = self.job('legacy')
        new, job = self.job('new', title='AI应用工程师')
        self.db.connection.execute('''INSERT INTO deliveries
            (job_id,status,reason_code,created_at,updated_at) VALUES(?,?,?,?,?)''',
            (old, 'failed', 'application_confirmed_greeting_unknown', self.stamp(10), self.stamp(10)))
        self.assertTrue(self.db.duplicate_for(job, self.cfg.engine.cooldown, self.now))
        self.assertNotIn(new, self.selected())

    def test_replies_block_new_role_and_obey_independent_window(self):
        old, _ = self.job('chat')
        new, job = self.job('new', platform='51job', title='AI工程师')
        self.cfg.engine.cooldown.company_days = 0
        self.db.add_reply(old, message_id='real', direction='inbound', body='好', occurred_at=self.stamp(10))
        self.assertTrue(self.db.duplicate_for(job, self.cfg.engine.cooldown, self.now))
        self.assertNotIn(new, self.selected())
        self.cfg.engine.cooldown.block_replied_company_days = 10
        self.assertFalse(self.db.duplicate_for(job, self.cfg.engine.cooldown, self.now))
        self.assertIn(new, self.selected())
        self.cfg.engine.cooldown.block_replied_company_days = 0
        self.assertFalse(self.db.duplicate_for(job, self.cfg.engine.cooldown, self.now))

    def test_system_messages_and_empty_replies_do_not_block(self):
        old, _ = self.job('chat')
        # The original chat is tracked for monitoring, not a new application.
        self.db.track_inbound_job(platform='boss', platform_job_id='chat')
        new, _ = self.job('new', title='AI工程师')
        self.db.add_reply(old, message_id='system', direction='system', body='已读', occurred_at=self.stamp(1))
        self.db.add_reply(old, message_id='empty', direction='inbound', body='  ', occurred_at=self.stamp(1))
        self.assertIn(new, self.selected())
        self.db.add_reply(old, message_id='outbound', direction='outbound', body='您好', occurred_at=self.stamp(1))
        self.assertNotIn(new, self.selected())

    def test_suffixes_and_missing_company(self):
        cfg = self.cfg.engine.cooldown
        for suffix in ('技术有限公司', '软件技术有限公司', '科技有限公司', '信息技术有限公司',
                       '网络科技有限公司', '软件有限公司', '股份公司', '股份有限公司', '有限责任公司'):
            with self.subTest(suffix=suffix):
                self.assertEqual(normalize('苏州示例'+suffix+'（上海分部）', cfg.company_patterns),
                                 normalize('苏州示例', cfg.company_patterns))
        prior = dict(platform='boss', company='', title='AI', attempted_at=self.now-86400)
        self.assertFalse(duplicate(prior, prior, cfg, self.now))

    def test_company_window_disabled_preserves_legacy_role_and_hr_policy(self):
        old, _ = self.job('old')
        _, other = self.job('other', title='AI工程师')
        _, same = self.job('same')
        self.db.record_delivery(old, status='sent', created_at=self.stamp(10))
        self.cfg.engine.cooldown.company_days = 0
        self.assertFalse(self.db.duplicate_for(other, self.cfg.engine.cooldown, self.now))
        self.assertTrue(self.db.duplicate_for(same, self.cfg.engine.cooldown, self.now))

    def test_company_window_independent_of_legacy_window_and_exact_boundary(self):
        old, _ = self.job('old')
        _, new = self.job('new', title='AI工程师')
        self.db.record_delivery(old, status='sent', created_at=self.stamp(10))
        self.cfg.engine.cooldown.days = 1
        self.assertTrue(self.db.duplicate_for(new, self.cfg.engine.cooldown, self.now))
        self.cfg.engine.cooldown.company_days = 10
        self.assertFalse(self.db.duplicate_for(new, self.cfg.engine.cooldown, self.now))

    def test_settings_whitelist_roundtrip_and_validation(self):
        from job_agent.config import load_config
        from job_agent.service.settings import update_settings
        self.assertEqual((CooldownSettings().company_days,
                          CooldownSettings().block_replied_company_days), (30, 30))
        changes = {'engine.cooldown.company_days': 0, 'engine.cooldown.block_replied_company_days': 45}
        self.assertTrue(update_settings(changes, confirm=True)['applied'])
        cfg = load_config().engine.cooldown
        self.assertEqual((cfg.company_days, cfg.block_replied_company_days), (0, 45))
        for field in ('company_days', 'block_replied_company_days'):
            for invalid in (-1, True, 1.5, '30', 3651):
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    CooldownSettings(**{field: invalid})

    def batch(self, jobs):
        return self.db.create_batch(jobs, {p: s.greeting for p, s in self.cfg.engine.platforms.items()},
            '', self.cfg.engine.model_dump())

    def test_final_check_blocks_history_arriving_after_planning(self):
        old, _ = self.job('old')
        self.db.track_inbound_job(platform='boss', platform_job_id='old')
        new, job = self.job('new', title='AI工程师')
        self.assertIn(new, self.selected())
        token = self.batch([job])
        self.db.record_delivery(old, status='sent', created_at=self.stamp(1))
        with patch.object(FakeAdapter, 'send_greeting') as send:
            confirm(self.db, self.cfg, token)
        send.assert_not_called()
        self.assertEqual(self.db.records()[0].reason, Reason.COOLDOWN)

    def test_planning_reserves_one_company_across_platforms_and_fills_other_slots(self):
        first, _ = self.job('one')
        second, _ = self.job('two', platform='51job', company='苏州示例', title='AI工程师')
        third, _ = self.job('three', company='另一家公司')
        excluded = {}
        chosen = self.selected(excluded)
        self.assertEqual(len(chosen & {first, second}), 1)
        self.assertIn(third, chosen)
        self.assertEqual(sum(p.get('company_cooldown', 0) for p in excluded.values()), 1)
        self.cfg.engine.cooldown.company_days = 0
        self.assertEqual(self.selected(), {first, second, third})

    def test_duplicate_old_company_does_not_starve_new_company_cohort(self):
        first, _ = self.job('one')
        second, _ = self.job('two')
        third, _ = self.job('three', company='另一家公司')
        chosen = {r['id'] for r in self.db.daily_candidates(self.cfg.engine, cutoff=second, clock=self.now)}
        self.assertEqual(len(chosen & {first, second}), 1)
        self.assertIn(third, chosen)

    def test_reply_arriving_after_early_check_blocks_atomic_final_reservation(self):
        old, _ = self.job('chat')
        _, job = self.job('new', title='AI工程师')
        token = self.batch([job])
        def applied(adapter):
            self.db.add_reply(old, message_id='late-reply', direction='inbound', body='好')
            return False
        with patch.object(FakeAdapter, 'check_applied', applied), patch.object(FakeAdapter, 'send_greeting') as send:
            confirm(self.db, self.cfg, token)
        send.assert_not_called()
        self.assertEqual(self.db.records()[0].reason, Reason.COOLDOWN)
        self.assertEqual(self.db.attempt_times('boss'), [])

    def test_interrupted_reservation_survives_reopening_worker_connection(self):
        _, first = self.job('one')
        _, second = self.job('two', platform='51job', title='AI工程师')
        self.db.add(first)
        self.db.add(second)
        self.assertTrue(self.db.reserve_effect(first, self.cfg.engine.cooldown, self.now))
        with SQLiteDeliveryStore(self.db.path) as reopened:
            self.assertFalse(reopened.reserve_effect(second, self.cfg.engine.cooldown, self.now))
        self.assertEqual([r.reason for r in self.db.records()], [Reason.INTERRUPTED, Reason.COOLDOWN])

    def test_disabled_company_rule_allows_different_roles_to_send(self):
        self.cfg.engine.cooldown.company_days = 0
        _, first = self.job('one')
        _, second = self.job('two', platform='51job', title='AI工程师')
        with patch.object(FakeAdapter, 'send_greeting') as send:
            confirm(self.db, self.cfg, self.batch([first, second]))
        self.assertEqual(send.call_count, 2)
        self.assertEqual({r.status for r in self.db.records()}, {Status.SENT})

    def test_other_companies_and_proven_pre_effect_failures_do_not_block(self):
        old, _ = self.job('old')
        same, job = self.job('new', title='AI工程师')
        self.db.record_delivery(old, status='failed', reason_code='precheck_error', created_at=self.stamp(1))
        self.assertFalse(self.db.duplicate_for(job, self.cfg.engine.cooldown, self.now))
        different, different_job = self.job('different', company='另一家软件有限公司')
        self.db.record_delivery(old, status='sent', created_at=self.stamp(1))
        self.assertFalse(self.db.duplicate_for(different_job, self.cfg.engine.cooldown, self.now))
        self.assertNotIn(same, self.selected())
        self.assertIn(different, self.selected())

    def test_parallel_different_roles_hr_and_platforms_reserve_before_send(self):
        self.cfg.delivery.max_parallel_platforms = 2
        old, first = self.job('one')
        other, second = self.job('two', platform='51job', company='苏州示例', title='AI工程师')
        self.db.connection.execute("UPDATE jobs SET hr_id=CAST(id AS TEXT),hr_name=CAST(id AS TEXT)")
        ready = threading.Barrier(2)
        loser_finished = threading.Event()
        original_reserve = SQLiteDeliveryStore.reserve_effect
        def applied(adapter):
            ready.wait(5)
            return False
        def reserve(store, *args):
            result = original_reserve(store, *args)
            if not result:
                loser_finished.set()
            return result
        def sending(adapter, text):
            # The other worker must stop while the winner is still in flight,
            # before any successful delivery receipt exists.
            self.assertTrue(loser_finished.wait(5))
        with patch.object(FakeAdapter, 'check_applied', applied), \
                patch.object(SQLiteDeliveryStore, 'reserve_effect', reserve), \
                patch.object(FakeAdapter, 'send_greeting', autospec=True, side_effect=sending) as send:
            confirm(self.db, self.cfg, self.batch([first, second]))
        self.assertEqual(send.call_count, 1)
        records = self.db.records()
        self.assertEqual(sum(r.status == Status.SENT for r in records), 1)
        self.assertEqual(sum(r.reason == Reason.COOLDOWN for r in records), 1)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM delivery_attempts').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
