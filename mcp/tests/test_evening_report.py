"""Offline tests for the 21:00 evening Telegram report and not_started retry cap."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from job_agent.config import Settings
from job_agent.engine.models import Job, Reason, Status
from job_agent.service import heartbeat
from job_agent.service.evening_report import (
    collect_daily_snapshot,
    render_evening_report,
    send_evening_report,
)
from job_agent.store import SQLiteDeliveryStore, Store


class EveningReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.db_path = self.home / 'jobs.sqlite3'
        self.tz = ZoneInfo('Asia/Shanghai')
        self.config = Settings.model_validate({
            'engine': {
                'timezone': 'Asia/Shanghai',
                'platforms': {
                    'boss': {'enabled': True, 'greeting_max_length': 200},
                    'zhilian': {'enabled': True, 'greeting_max_length': 200},
                    '51job': {'enabled': True, 'greeting_mode': 'none', 'greeting': '', 'greeting_max_length': 200, 'attachment_name': '测试简历'},
                    'nowcoder': {'enabled': True, 'greeting_mode': 'none', 'greeting': '', 'greeting_max_length': 200},
                },
                'monitor': {'platforms': ['boss', 'zhilian', '51job', 'nowcoder']},
            },
            'collect': {
                'filters': {
                    'title_include': ['AI应用', 'Agent', '大模型'],
                    'title_exclude': ['实习'],
                    'company_exclude': ['示例银行'],
                },
            },
            'notify': {
                'enabled': True,
                'telegram_topics': ['reply', 'user_action'],
                'evening_report': {'enabled': True, 'hour': 21, 'minute': 0},
                'channels': {'telegram': {'type': 'telegram', 'enabled': True, 'chat_id': 'fixture'}},
            },
        })

    def test_snapshot_render_and_schedule_dedup(self):
        today = datetime.now(self.tz)
        before_nine = today.replace(hour=20, minute=59, second=0, microsecond=0).timestamp()
        at_nine = today.replace(hour=21, minute=0, second=0, microsecond=0).timestamp()

        with Store(self.db_path) as store:
            j_boss = store.upsert_job(platform='boss', platform_job_id='b1', company='示例智能A',
                                      title='AI应用开发工程师', city='苏州', salary='15-25K')
            j_zl = store.upsert_job(platform='zhilian', platform_job_id='z1', company='示例科技B',
                                    title='Agent开发工程师', city='上海', salary='18-28K')
            j_51 = store.upsert_job(platform='51job', platform_job_id='f1', company='示例制造C',
                                    title='大模型应用工程师', city='杭州', salary='14-22K')
            # Today's deliveries
            store.record_delivery(j_boss, status='sent', greeting='您好，我对岗位感兴趣')
            store.record_delivery(j_zl, status='sent', reason_code='application_confirmed_greeting_unknown',
                                  greeting='您好')
            store.record_delivery(j_51, status='sent', reason_code='application_confirmed_attachment_unknown')
            # Add one relevant inbound reply and one irrelevant cold-inbound spam reply
            store.add_reply(j_boss, message_id='c1:1', direction='inbound', body='明天面试吗？',
                            occurred_at=today.isoformat())
            store.connection.execute("UPDATE replies SET classification='interview' WHERE message_id='c1:1'")
            spam = store.track_inbound_job(platform='boss', platform_job_id='spam1',
                                           company='示例银行信用卡中心', title='业务助理')
            store.add_reply(spam['id'], message_id='c2:1', direction='inbound', body='介绍工作吗？',
                            occurred_at=today.isoformat())
            store.connection.execute("UPDATE replies SET classification='question' WHERE message_id='c2:1'")

            snap = collect_daily_snapshot(store, self.config, now=at_nine)
            self.assertEqual(snap['totals']['sent'], 3)
            self.assertEqual(snap['totals']['greetings'], 1)
            self.assertEqual(snap['totals']['greeting_unknown'], 1)
            self.assertEqual(snap['totals']['replies'], 1)
            self.assertEqual(snap['totals']['interviews'], 1)

            title, body = render_evening_report(snap, self.config)
            self.assertIn(today.date().isoformat(), title)
            self.assertIn('投递 3 家', body)
            self.assertIn('打招呼 1 个', body)
            self.assertIn('示例智能A', body)
            self.assertIn('示例科技B', body)
            self.assertIn('示例制造C', body)
            self.assertNotIn('示例银行', body)

            # Before 21:00 -> scheduled send does nothing
            with patch('job_agent.notify.send_one', return_value={'success': True}) as send:
                res = send_evening_report(store, self.config, now=before_nine, scheduled=True)
                self.assertEqual(res['reason'], 'before_time')
                send.assert_not_called()

                # At 21:00 -> sends once, second call deduplicates
                res1 = send_evening_report(store, self.config, now=at_nine, scheduled=True)
                self.assertEqual(res1['sent'], 1)
                res2 = send_evening_report(store, self.config, now=at_nine + 300, scheduled=True)
                self.assertEqual(res2['sent'], 0)
                self.assertEqual(res2['skipped'], 1)
                self.assertEqual(send.call_count, 1)

                # Explicit manual force push still works
                res3 = send_evening_report(store, self.config, now=at_nine + 600, force=True)
                self.assertEqual(res3['sent'], 1)
                self.assertEqual(send.call_count, 2)

    def test_heartbeat_triggers_evening_report_at_21_00(self):
        at_nine = datetime(2026, 12, 21, 21, 1, tzinfo=self.tz).timestamp()
        self.config.daily.enabled = False
        with patch('job_agent.notify.send_one', return_value={'success': True}) as send:
            heartbeat.run_once(self.config, self.home, send=lambda t, x: True, now=at_nine)
            self.assertEqual(send.call_count, 1)
            self.assertIn('今日求职汇总 · 2026-12-21', send.call_args.args[1])
            # Next 5-minute heartbeat does not resend
            heartbeat.run_once(self.config, self.home, send=lambda t, x: True, now=at_nine + 300)
            self.assertEqual(send.call_count, 1)

    def test_not_started_retry_exhausted_caps_poison_pill_jobs(self):
        with SQLiteDeliveryStore(self.db_path, dry_run=True) as db:
            jid = db.upsert_job(platform='nowcoder', platform_job_id='475028',
                                url='https://www.nowcoder.com/jobs/detail/475028',
                                company='示例企业', title='AI应用开发工程师', city='苏州',
                                salary='15-20K', jd='负责AI应用与Agent开发工作，至少五十个字的完整岗位描述信息。')
            job = Job('nowcoder', '475028', 'https://www.nowcoder.com/jobs/detail/475028')
            db.add(job)
            # First two not_started skips are still rebindable; 3rd exhausts retries.
            for expected in (True, True, False):
                db.update(job, Status.SKIPPED, Reason.NOT_STARTED, error_detail='popup questionnaire')
                row = db.connection.execute('SELECT * FROM delivery_queue WHERE job_id=?', (jid,)).fetchone()
                self.assertEqual(db.daily_rebindable(row, job, self.config.engine.model_dump()), expected)
            exclusions = {}
            cands = db.daily_candidates(self.config.engine, cutoff=0, planning_exclusions=exclusions)
            self.assertEqual([c['id'] for c in cands], [])
            self.assertEqual(exclusions.get('nowcoder', {}).get('not_started_retry_exhausted'), 1)
