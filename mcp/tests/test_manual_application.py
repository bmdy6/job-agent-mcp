import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta
from unittest.mock import patch

from job_agent.cli import main
from job_agent.config import Settings, load_config
from job_agent.domain.fit import city_block
from job_agent.engine.models import Job
from job_agent.monitor.repository import ingest
from job_agent.platforms.base import ReplyEvent
from job_agent.service.daily import daily_once
from job_agent.service.deliver import drain_daily_notifications, preview
from job_agent.service.fit_replay import application_hold_ids
from job_agent.service.s_tier_digest import select_digest_candidates
from job_agent.service.settings import update_settings
from job_agent.store import SQLiteDeliveryStore
from job_agent.store.scoring import reserve, save_score


class ManualApplicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.db = SQLiteDeliveryStore(dry_run=False)
        self.addCleanup(self.db.close)
        self.cfg = Settings(
            engine={'dry_run': False, 'live_send_enabled': True, 'fit': {'max_floor_k': 20},
                    'platforms': {'boss': {'enabled': True, 'greeting': '你好，我想了解团队的项目。',
                                           'greeting_max_length': 100, 'daily_limit': 10}}},
            daily={'enabled': True, 'collect_enabled': False, 'deliver_enabled': True},
            tiering={'enabled': True, 'city_bonuses': {'苏州': 30}},
            notify={'enabled': True, 'delivery_summary': False, 'channels': {
                'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'fixture'},
                'other': {'type': 'webhook', 'enabled': True}}})
        self.stamp = datetime.fromisoformat('2026-12-01T10:00:00+08:00')
        sender = patch('job_agent.notify.send_one', return_value={'success': True})
        self.send = sender.start()
        self.addCleanup(sender.stop)

    def add(self, key, **fields):
        values = dict(city='苏州·昆山', company='示例'+key, title='开发工程师',
                      salary='16-25K', legacy_score=60, url='https://' + 'example.invalid/' + key)
        return self.db.upsert_job(platform='boss', platform_job_id=key, **(values | fields))

    def run_daily(self):
        self.cfg.tiering.manual_application.enabled = True
        with patch('job_agent.store.database.now', return_value=self.stamp.isoformat()), \
             patch('job_agent.service.safety.try_auto_resume_paused_platforms', return_value={}), \
             patch('job_agent.service.daily.confirm') as confirm:
            report = daily_once(config=self.cfg, confirm_fn=confirm)
            confirm.assert_not_called()
        return report

    def tick(self, day, hour=10):
        from job_agent.service.s_tier_digest import run_manual_digest
        stamp = (self.stamp + timedelta(days=day)).replace(hour=hour)
        with patch('job_agent.store.database.now', return_value=stamp.isoformat()):
            run_manual_digest(self.db, self.cfg, now=stamp)

    def test_settings_and_city(self):
        policy = self.cfg.tiering.manual_application
        self.assertFalse(policy.enabled)
        self.assertEqual(policy.min_tier_score, 90)
        self.assertEqual(policy.cities, ['苏州', '昆山', '太仓', '常熟', '张家港'])
        update_settings({'tiering.manual_application.enabled': True,
                         'tiering.manual_application.cities': ['昆山'],
                         'tiering.manual_application.min_tier_score': 85}, confirm=True, reason='fixture')
        self.assertEqual(load_config().tiering.manual_application.min_tier_score, 85)
        for bad in ([], [' ']):
            with self.assertRaises(ValueError):
                update_settings({'tiering.manual_application.cities': bad})
        self.assertIsNone(city_block('苏州·昆山市', '', '工作地点：昆山', policy.cities))
        self.assertTrue(city_block('苏州·昆山', '', '工作地点：上海', policy.cities + ['上海']))
        for city in ('苏州路', '苏州/上海', '上海·苏州路'):
            self.assertTrue(city_block(city, '', '', policy.cities))

    def test_real_daily_holds_a_and_s_before_quota_and_never_revives(self):
        ident = self.add('a')
        self.add('s', salary='10-15K', legacy_score=40)
        self.add('over', salary='21-25K')
        self.cfg.greetings.generate.enabled = True
        self.cfg.engine.platforms['boss'].daily_limit = 0
        with patch('job_agent.service.greeting_generation.generate', side_effect=AssertionError):
            report = self.run_daily()
        self.assertEqual(report['selected'], [])
        self.assertEqual(report['planning_exclusions']['boss']['manual_application'], 2)
        self.assertEqual(self.send.call_count, 2)
        self.assertFalse(select_digest_candidates(self.db, self.cfg))
        body = self.send.call_args_list[0].args[2]
        for value in ('BOSS', '示例', '开发工程师', '苏州·昆山', '90 分', 'example.invalid',
                      '您好，我想了解团队的项目。'):
            self.assertIn(value, body)
        self.assertEqual(self.send.call_args.kwargs['topic'], 's_tier_digest')
        self.assertEqual(self.db.list_deliveries(), [])
        self.cfg.tiering.manual_application.enabled = False
        self.cfg.engine.platforms['boss'].daily_limit = 10
        self.add('a', city='无锡', legacy_score=1)
        with SQLiteDeliveryStore(dry_run=False) as reopened:
            self.assertFalse(reopened.daily_candidates(self.cfg.engine, cutoff=100))
            with self.assertRaises(ValueError):
                preview(reopened, self.cfg, job_ids=[ident], daily=True)
            row = reopened.get_job(ident)
            self.assertFalse(reopened.reserve_effect(Job('boss', 'a', row['url']), self.cfg.engine.cooldown, 1))
            self.assertEqual(reopened.list_deliveries(), [])

    def test_other_cities_below_threshold_and_native_score(self):
        low = self.add('low', legacy_score=59)
        other = self.add('other', city='上海·苏州路', legacy_score=99)
        high = self.db.get_job(self.add('native', city='昆山市', legacy_score=0))
        reserve(self.db, 'fixture', [high], {}, self.cfg.scoring, 'fixture')
        save_score(self.db, 'fixture', high['id'], {'score': 90, 'reason': 'fixture'},
                   settings=self.cfg.scoring, fingerprint='fixture', remaining=None, usage={},
                   tier='', job_snapshot=high)
        self.cfg.tiering.manual_application.enabled = True
        manual = []
        selected = self.db.daily_candidates(self.cfg.engine, cutoff=100, tiering=self.cfg.tiering,
                                            manual_candidates=manual)
        self.assertEqual({j['id'] for j in selected}, {low, other})
        self.assertEqual([j['id'] for j in manual], [high['id']])

    def test_reminder_limit_and_day_boundary(self):
        self.add('one')
        self.run_daily()
        self.tick(0, 18)
        self.tick(1, 8)
        self.assertEqual(self.send.call_count, 1)
        for day in range(1, 6):
            self.tick(day)
            self.tick(day, 18)
        self.assertEqual(self.send.call_count, 4)
        self.assertIn('提醒', self.send.call_args.args[1])

    def test_stop_on_monitor_delivery_closure_or_cli(self):
        ids = {key: self.add(key) for key in ('out', 'skip', 'applied', 'closed', 'held', 'deleted', 'already')}
        self.run_daily()
        self.assertEqual(self.send.call_count, len(ids))
        event = ReplyEvent('boss', 'fixture', 'out', '', '', 'outgoing', '', self.stamp.timestamp())
        self.assertEqual(ingest(self.db, 'boss', [event]), 1)
        self.db.record_delivery(ids['closed'], status='skipped', reason_code='job_closed')
        self.db.record_delivery(ids['held'], status='unverified')
        self.db.record_delivery(ids['already'], status='skipped', reason_code='already_applied')
        self.add('deleted', deleted_at=self.stamp.isoformat())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for action in ('applied', 'skip'):
                for _ in range(2):
                    self.assertEqual(main(['digest', 'mark', str(ids[action]), action]), 0)
            self.assertNotEqual(main(['digest', 'mark', '999', 'skip']), 0)
        self.assertIn(str(ids['applied']), application_hold_ids(self.db))
        self.assertNotIn(str(ids['skip']), application_hold_ids(self.db))
        self.tick(1)
        self.assertEqual(self.send.call_count, len(ids))

    def test_whitelist_failed_retry_and_late_receipt(self):
        ident = self.add('retry')
        self.cfg.notify.telegram_topics = []
        self.run_daily()
        self.send.assert_not_called()
        self.cfg.notify.telegram_topics = ['s_tier_digest']
        self.send.return_value = {'success': False, 'error_code': 'transport'}
        self.tick(1)
        self.send.return_value = {'success': True}
        self.tick(2)
        self.tick(2, 18)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(len(self.db.notifications()), 1)
        self.send.return_value = {'success': False, 'error_code': 'transport'}
        self.tick(3)
        self.db.add_reply(ident, direction='outbound', message_id='fixture', body='')
        drain_daily_notifications(self.db, self.cfg)
        self.tick(4)
        self.assertEqual(self.send.call_count, 3)
        self.assertFalse(self.db.notifications(pending=True))

    def test_named_child_and_original_city_conflict_guard(self):
        self.assertTrue(city_block('苏州·昆山', '', '工作地点：昆山', ['苏州']))
        self.assertTrue(city_block('苏州·昆山', '', '', ['昆山']))
        self.cfg.tiering.manual_application.cities = ['昆山']
        self.add('child')
        self.run_daily()
        self.assertEqual(self.send.call_count, 1)

    def test_pre_effect_deferral_does_not_silence_cards_or_allow_followup(self):
        from job_agent.store.followup import eligible
        job = self.add('deferred')
        self.db.record_delivery(job, status='pending', reason_code='daily_limit')
        self.db.record_delivery(self.add('unknown'), status='pending')
        self.run_daily()
        self.assertEqual(self.send.call_count, 1)
        self.assertIn('示例deferred', self.send.call_args.args[2])
        self.db.record_delivery(job, status='sent', created_at=self.stamp.isoformat())
        self.assertIsNone(eligible(self.db, job, self.cfg.followup, self.cfg.engine,
                                   (self.stamp + timedelta(days=4)).timestamp()))

    def test_single_attempt_per_day_even_on_timeout_and_channel_change(self):
        self.add('single')
        self.run_daily()
        self.send.return_value = {'success': False, 'error_code': 'transport'}
        self.tick(1)
        self.tick(1, 18)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.send.call_args.kwargs['retries'], 0)
        self.send.return_value = {'success': True}
        self.tick(2)
        self.cfg.notify.channels['second'] = self.cfg.notify.channels.pop('tg')
        self.tick(2, 18)
        self.assertEqual(self.send.call_count, 3)

    def test_timeouts_consume_limited_attempts_and_obey_reminder_hours(self):
        self.add('timeout')
        self.run_daily()
        self.send.return_value = {'success': False, 'error_code': 'transport'}
        self.tick(1)
        self.tick(2, 7)
        self.assertEqual(self.send.call_count, 2)
        for day in range(2, 8):
            self.tick(day)
        self.assertEqual(self.send.call_count, 4)

    def test_changed_destination_never_inherits_failed_card(self):
        self.add('lost')
        self.send.return_value = {'success': False, 'error_code': 'transport'}
        self.run_daily()
        self.cfg.notify.channels['second'] = self.cfg.notify.channels.pop('tg')
        self.tick(1)
        self.assertEqual(self.send.call_count, 1)
        with patch('job_agent.cli.load_config', return_value=self.cfg), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(['digest', 'pending']), 0)
        self.assertIn('示例lost', out.getvalue())
        self.assertIn('待补发', out.getvalue())

    def test_mark_applied_respects_company_cooldown_without_receipt(self):
        ident = self.add('owner')
        self.run_daily()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(['digest', 'mark', str(ident), 'applied']), 0)
        self.add('second', company='示例owner', city='上海', legacy_score=20)
        self.assertFalse(self.db.daily_candidates(self.cfg.engine, cutoff=100))
        self.assertEqual(self.db.list_deliveries(), [])

    def test_priority_applies_to_ordinary_tiered_jobs(self):
        self.cfg.engine.city_priority = ['苏州', '昆山']
        self.cfg.tiering.manual_application.enabled = True
        self.add('shanghai', city='上海', legacy_score=89)
        local = self.add('local', city='昆山', legacy_score=50)
        selected = self.db.daily_candidates(self.cfg.engine, cutoff=100, tiering=self.cfg.tiering,
                                            max_per_platform=1)
        self.assertEqual([j['id'] for j in selected], [local])

    def test_daily_batches_only_include_ordinary_jobs_and_stale_previews_fail(self):
        import json
        high = self.add('owner')
        ordinary = self.add('ordinary', city='无锡', legacy_score=85)
        token = json.loads(preview(self.db, self.cfg, job_ids=[high], daily=True))['token']
        self.cfg.tiering.manual_application.enabled = True
        batches = []

        def fake_confirm(store, config, batch, **kwargs):
            batches.extend(store.identity(j)['id'] for j in store.batch_jobs(batch))

        with patch('job_agent.service.safety.try_auto_resume_paused_platforms', return_value={}):
            report = daily_once(config=self.cfg, confirm_fn=fake_confirm)
        self.assertEqual(report['selected'], [ordinary])
        self.assertEqual(batches, [ordinary])
        with self.assertRaises(ValueError):
            self.db.confirm_batch(token, config=self.cfg.engine.model_dump(), daily=True)
        self.assertEqual(self.db.get_batch(token)['status'], 'pending')
        self.assertEqual(self.db.list_deliveries(), [])

    def test_later_cross_platform_application_stops_a_queued_reminder(self):
        self.add('first')
        self.run_daily()
        self.send.return_value = {'success': False, 'error_code': 'transport'}
        self.tick(1)
        other = self.db.upsert_job(platform='zhilian', platform_job_id='other',
                                   company='示例first', title='开发工程师')
        self.db.record_delivery(other, status='sent')
        self.tick(2)
        self.assertEqual(self.send.call_count, 2)
        self.assertFalse(self.db.notifications(pending=True))
