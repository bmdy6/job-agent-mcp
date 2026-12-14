import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from job_agent.cli import main
from job_agent.config import NotifySettings, Settings
from job_agent.notification_topics import entry_topic
from job_agent.service.daily import daily_once
from job_agent.service.deliver import drain_daily_notifications
from job_agent.service.s_tier_digest import render_digest, run_scheduled_digest, select_digest_candidates
from job_agent.store import Store
from job_agent.store.readonly import append_application_event, snapshot
from job_agent.store.scoring import reserve, save_score


class STierDigestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.store = Store()
        self.addCleanup(self.store.close)
        self.config = Settings(
            daily={'enabled': True, 'collect_enabled': False},
            engine={'title_include': ['Agent'], 'fit': {'require_weekends': True, 'review_jd_terms': ['知识库']}},
            notify={'enabled': True, 's_tier_digest': {'enabled': True}, 'channels': {
                'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'fixture'},
                'hook': {'type': 'webhook', 'enabled': True},
            }},
        )
        self.noon = datetime.fromisoformat('2026-11-30T12:30:00+08:00')

    def add(self, key, **fields):
        job = dict(company='示例公司', title='Agent工程师', city='示例市·示例区', salary='15-25K',
                   jd='负责知识库开发，周末双休', legacy_score=65,
                   collected_at='2026-11-29T08:00:00+00:00', url=f'https://example.invalid/{key}')
        return self.store.upsert_job(platform='boss', platform_job_id=key, **(job | fields))

    def keys(self):
        return {r[0] for r in self.store.connection.execute('SELECT source_key FROM source_history')}

    def test_config_defaults_and_bounds(self):
        self.assertEqual(NotifySettings().s_tier_digest.model_dump(), dict(
            enabled=False, hours=[12, 18], max_items=5, include_review_candidates=True, min_tier_score=50.0))
        for key, value in [('hours', [-1]), ('hours', [24]), ('hours', [True]), ('max_items', 0), ('max_items', 21)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                NotifySettings(s_tier_digest={key: value})

    def test_read_only_selection_ranks_both_sources_and_excludes_application_evidence(self):
        older = self.add('older')
        newer = self.add('newer', collected_at='2026-11-29T12:00:00+00:00')
        review = self.add('weekends', jd='负责知识库开发', legacy_score=70)
        role = self.add('role', title='软件工程师', legacy_score=55)
        native = self.store.get_job(self.add('native', legacy_score=0))
        reserve(self.store, 'fixture', [native], {}, self.config.scoring, 'fixture')
        save_score(self.store, 'fixture', native['id'], {'score': 80, 'reason': 'fixture'},
                   settings=self.config.scoring, fingerprint='fixture', remaining=None, usage={},
                   tier='', job_snapshot=native)
        self.add('low', legacy_score=49)
        self.add('low-review', jd='负责知识库开发', legacy_score=49)
        self.add('hard-block', jd='负责知识库开发，大小周', legacy_score=100)
        self.add('legacy-sent', legacy_status='sent')
        self.add('deleted', deleted_at='2026-11-30T02:00:00+00:00')
        for status in ('sent', 'unverified', 'pending'):
            self.store.record_delivery(self.add(status), status=status)
        self.store.record_delivery(self.add('already'), status='skipped', reason_code='already_applied')
        append_application_event(dict(job_id=self.add('manual'), event='manual_applied', time=self.noon.isoformat()))
        with snapshot() as store:
            rows = select_digest_candidates(store, self.config)
            self.assertEqual([row['id'] for row in rows], [native['id'], review, newer, older, role])
            self.assertEqual([row.get('reason') for row in rows], [None, 'unknown_weekends', None, None, 'review_role'])
            self.assertEqual(select_digest_candidates(store, self.config, limit=2), rows[:2])
            self.config.notify.s_tier_digest.include_review_candidates = False
            self.assertEqual(select_digest_candidates(store, self.config), [rows[i] for i in (0, 2, 3)])
        self.assertEqual(self.store.notifications(), [])

    def test_s_tier_passes_a_higher_digest_score_floor(self):
        ident = self.add('s-tier', legacy_score=55, salary='10-15K')
        self.config.tiering.enabled = True
        self.config.notify.s_tier_digest.min_tier_score = 90
        row, = select_digest_candidates(self.store, self.config)
        self.assertEqual((row['id'], row['tier'], row['tier_score']), (ident, 'S', 85))

    def test_mobile_card(self):
        self.add('s-tier', hr_name='李经理')
        self.add('review', jd='负责知识库开发', legacy_score=55)
        title, body = render_digest(select_digest_candidates(self.store, self.config), self.config, now=self.noon)
        self.assertEqual(title, '⭐ 精选岗位汇总（11-30 12:30 · 2 个）')
        first, second = body.split('\n\n')
        self.assertEqual(first.splitlines(), [
            '示例公司 | Agent工程师', '15-25K · 示例区 · 双休 · BOSS',
            '筛选通过 · 65 分 · https://example.invalid/s-tier', '李经理您好，我对这个岗位感兴趣，方便聊聊吗？',
        ])
        self.assertIn('双休待确认', second)
        self.assertIn('待确认双休 · 55 分', second)
        self.assertEqual(len(second.splitlines()), 4)

    def test_schedule_empty_silence_and_durable_job_and_slot_dedup(self):
        with patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            self.assertIsNone(run_scheduled_digest(self.store, self.config, now=self.noon))
            first = self.add('first', legacy_score=75)
            self.assertIsNone(run_scheduled_digest(self.store, self.config, now=self.noon - timedelta(hours=1)))
            self.config.notify.s_tier_digest.enabled = False
            self.assertIsNone(run_scheduled_digest(self.store, self.config, now=self.noon))
            self.config.notify.s_tier_digest.enabled = True
            self.config.notify.telegram_topics = ['reply']
            self.assertIsNone(run_scheduled_digest(self.store, self.config, now=self.noon))
            self.assertEqual(self.keys(), set())
            self.assertEqual(self.store.notifications(), [])
            send.assert_not_called()
            self.config.notify.telegram_topics.append('s_tier_digest')
            self.assertIsNotNone(run_scheduled_digest(self.store, self.config, now=self.noon))
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs['topic'], 's_tier_digest')
            first_row, = self.store.notifications()
            self.assertEqual((first_row['status'], entry_topic(first_row)), ('sent', 's_tier_digest'))
            self.assertEqual(self.keys(), {f's_tier_digest:job:{first}', 's_tier_digest:slot:2026-11-30:12'})
            second = self.add('second', jd='负责知识库开发')
            with Store() as reopened:
                self.assertIsNone(run_scheduled_digest(reopened, self.config, now=self.noon + timedelta(minutes=15)))
                self.assertEqual([row['id'] for row in select_digest_candidates(reopened, self.config)], [second])
                self.assertIsNotNone(run_scheduled_digest(reopened, self.config, now=self.noon + timedelta(hours=6)))
                self.assertIsNone(run_scheduled_digest(reopened, self.config, now=self.noon + timedelta(days=1)))
            self.assertEqual(send.call_count, 2)
            body = send.call_args.args[2]
            self.assertIn('https://example.invalid/second', body)
            self.assertNotIn('https://example.invalid/first', body)
            self.assertNotIn('s_tier_digest:slot:2026-12-01:12', self.keys())
            self.assertEqual(self.store.list_deliveries(), [])

    def test_failed_send_retries_frozen_digest_when_enabled(self):
        self.add('first')
        with patch('job_agent.notify.send_one', return_value={'success': False, 'error_code': 'transport'}) as send:
            run_scheduled_digest(self.store, self.config, now=self.noon)
        original_args = send.call_args.args
        self.add('first', title='Agent新标题')
        self.add('second')
        with Store() as reopened, patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            self.config.notify.s_tier_digest.enabled = False
            drain_daily_notifications(reopened, self.config)
            send.assert_not_called()
            self.config.notify.s_tier_digest.enabled = True
            self.assertIsNone(run_scheduled_digest(reopened, self.config, now=self.noon))
            send.assert_called_once()
            self.assertEqual(send.call_args.args, original_args)
            row, = reopened.notifications()
            self.assertEqual((row['status'], row['attempts']), ('sent', 2))

    def test_queue_failure_rolls_back_intent_and_markers(self):
        self.add('first')
        self.store.connection.execute("""CREATE TEMP TRIGGER fail_digest_marker
            BEFORE INSERT ON source_history BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        from sqlite3 import IntegrityError
        with patch('job_agent.notify.send_one') as send, self.assertRaises(IntegrityError):
            run_scheduled_digest(self.store, self.config, now=self.noon)
        send.assert_not_called()
        self.assertEqual(self.store.notifications(), [])
        self.assertEqual(self.keys(), set())

    def test_large_digest_keeps_each_card_and_link_together(self):
        self.config.notify.s_tier_digest.max_items = 20
        for index in range(20):
            self.add(str(index), url=f'https://example.invalid/{index}/' + 'x' * 350)
        with patch.dict(os.environ, JOB_AGENT_TG_BOT_TOKEN='fixture'), \
             patch('job_agent.notify.post', return_value={'ok': True}) as transport:
            run_scheduled_digest(self.store, self.config, now=self.noon)
        self.assertGreater(transport.call_count, 1)
        payloads = [call.args[1]['text'] for call in transport.call_args_list]
        for index in range(20):
            url = f'https://example.invalid/{index}/' + 'x' * 350
            self.assertEqual(sum(url + '\n您好，我对这个岗位感兴趣，方便聊聊吗？' in body for body in payloads), 1)
        self.assertTrue(all(len(body.encode('utf-16-le')) // 2 <= 4096 for body in payloads))

    def test_dry_run_and_cli_preview_do_not_send_or_write(self):
        self.add('preview')
        with snapshot() as store:
            expected = run_scheduled_digest(store, self.config, now=self.noon, dry_run=True)
        self.assertIn('https://example.invalid/preview', expected[1])
        with redirect_stdout(io.StringIO()) as output, patch('job_agent.notify.send_one') as send:
            self.assertEqual(main(['digest', 'preview']), 0)
            send.assert_not_called()
        self.assertIn('精选岗位汇总', output.getvalue())
        self.assertIn('https://example.invalid/preview', output.getvalue())
        self.assertEqual(self.store.notifications(), [])
        self.assertEqual(self.keys(), set())
        self.assertEqual(self.store.list_deliveries(), [])
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), \
             redirect_stderr(io.StringIO()), patch('job_agent.notify.send_one') as send:
            self.assertEqual(main(['digest', 'preview']), 1)
            send.assert_not_called()
            self.assertEqual(list(Path(home).iterdir()), [])

    def test_daily_runs_digest_nonfatally_and_keeps_checking_completed_days(self):
        with patch('job_agent.service.s_tier_digest.run_scheduled_digest', side_effect=RuntimeError) as digest:
            result = daily_once(config=self.config)
            self.assertEqual(result['status'], 'completed')
            digest.assert_called_once()
        with patch('job_agent.service.s_tier_digest.run_scheduled_digest') as digest, \
             patch('job_agent.service.daily.wait_until_active'):
            self.assertTrue(daily_once(config=self.config, scheduled=True)['already_completed'])
            digest.assert_called_once()
