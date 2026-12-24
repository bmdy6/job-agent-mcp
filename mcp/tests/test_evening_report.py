"""Offline tests for the 21:00 evening Telegram report and not_started retry cap."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from job_agent import notify
from job_agent.config import Settings, TelegramSettings
from job_agent.engine.models import Job, Reason, Status
from job_agent.platforms.spec import is_trusted_chat_url
from job_agent.service import heartbeat
from job_agent.service.evening_report import (
    collect_daily_snapshot,
    render_evening_report,
    render_evening_report_with_links,
    send_evening_report,
)
from job_agent.service.reply_classification import classify, effective_category
from job_agent.store import SQLiteDeliveryStore, Store
from tests._pbt import Strategy, forall, st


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

    def test_evening_report_includes_cross_platform_unreplied_and_links_with_fenced_table(self):
        now = datetime(2026, 12, 23, 21, 0, tzinfo=self.tz)
        with Store(self.db_path) as store:
            # 1. BOSS unreplied multi-question ending with '嘛' stored as legacy 'other' -> rescued!
            j_q = store.upsert_job(platform='boss', platform_job_id='q1', company='绘梦示例', title='AI应用开发')
            store.record_delivery(j_q, status='sent')
            store.add_reply(
                j_q,
                message_id='conv_q:1',
                direction='inbound',
                body='上班时间9:30-19:00，能接受单休吗，能随时到岗吗，目前在深圳嘛',
                occurred_at=(now - timedelta(hours=6)).isoformat(),
                chat_url='https://www.zhipin.com/web/geek/chat?id=abc123&source=0',
            )
            store.connection.execute("UPDATE replies SET classification='other' WHERE message_id='conv_q:1'")

            # 2. BOSS already replied -> MUST NOT appear in unreplied
            j_done = store.upsert_job(platform='boss', platform_job_id='d1', company='已回示例', title='Agent开发')
            store.record_delivery(j_done, status='sent')
            store.add_reply(
                j_done,
                message_id='conv_d:1',
                direction='inbound',
                body='请问熟悉哪些语言？',
                occurred_at=(now - timedelta(days=2)).isoformat(),
                chat_url='https://www.zhipin.com/web/geek/chat?id=done1&source=0',
            )
            store.connection.execute("UPDATE replies SET classification='question' WHERE message_id='conv_d:1'")
            store.add_reply(
                j_done,
                message_id='conv_d:2',
                direction='outbound',
                body='主力 Python 与 TypeScript',
                occurred_at=(now - timedelta(hours=5)).isoformat(),
            )

            # 3. Zhilian unreplied interview (6 days ago) -> MUST rank ahead of question!
            j_iv = store.upsert_job(platform='zhilian', platform_job_id='iv1', company='天创示例', title='智能体开发')
            store.record_delivery(j_iv, status='sent')
            store.add_reply(
                j_iv,
                message_id='zl_iv:1',
                direction='inbound',
                body='您好，诚邀您参加线下面试，请问明天下午方便吗？',
                occurred_at=(now - timedelta(days=6)).isoformat(),
                chat_url='https://i.zhaopin.com/im?sessionId=sess_iv',
            )
            store.connection.execute("UPDATE replies SET classification='interview' WHERE message_id='zl_iv:1'")

            # 4. Soft rejections / passive evaluation wait / 51job synthetic status -> MUST NOT appear
            j_wait = store.upsert_job(platform='boss', platform_job_id='w1', company='等待评估示例', title='AI应用')
            store.record_delivery(j_wait, status='sent')
            store.add_reply(
                j_wait,
                message_id='conv_w:1',
                direction='inbound',
                body='好的 我先评估下简历，合适我们会在1-2天内电话联系你面试',
                occurred_at=(now - timedelta(days=1)).isoformat(),
            )
            store.connection.execute("UPDATE replies SET classification='interview' WHERE message_id='conv_w:1'")

            j_closed = store.upsert_job(platform='boss', platform_job_id='cl1', company='关闭示例', title='AI应用')
            store.record_delivery(j_closed, status='sent')
            store.add_reply(
                j_closed,
                message_id='conv_cl:1',
                direction='inbound',
                body='我们认真审阅了您的简历，但暂不完全匹配岗位情况。',
                occurred_at=(now - timedelta(days=1)).isoformat(),
            )
            store.connection.execute("UPDATE replies SET classification='other' WHERE message_id='conv_cl:1'")

            j_51 = store.upsert_job(platform='51job', platform_job_id='s51', company='状态示例', title='AI工程师')
            store.record_delivery(j_51, status='sent')
            store.add_reply(
                j_51,
                message_id='51job-status:s51:已查阅',
                direction='inbound',
                body='51job 状态变化，没有正文\n申请状态：已查阅',
                occurred_at=(now - timedelta(hours=2)).isoformat(),
                id_origin='application_status',
            )

            # 5. Untrusted chat_url -> item appears, but link is stripped
            j_badurl = store.upsert_job(platform='nowcoder', platform_job_id='nc1', company='牛客示例', title='Agent开发')
            store.record_delivery(j_badurl, status='sent')
            store.add_reply(
                j_badurl,
                message_id='nc:1',
                direction='inbound',
                body='方便发一份最新简历吗？',
                occurred_at=(now - timedelta(hours=3)).isoformat(),
                chat_url='https://evil.invalid/phish',
            )
            store.connection.execute("UPDATE replies SET classification='resume_request' WHERE message_id='nc:1'")

            snap = collect_daily_snapshot(store, self.config, now=now.timestamp())
            self.assertEqual(snap['totals']['unreplied'], 3)
            self.assertEqual([item['company'] for item in snap['unreplied']], ['天创示例', '牛客示例', '绘梦示例'])
            self.assertEqual([item['category'] for item in snap['unreplied']], ['interview', 'resume_request', 'question'])

            title, body, links = render_evening_report_with_links(snap, self.config)
            self.assertIn('待回复 3 条', body)
            self.assertIn('⏰ 待回复 HR 消息（共 3 条，点击直达聊天）：', body)
            self.assertIn('能接受单休吗', body)
            self.assertNotIn('已回示例', body)
            self.assertNotIn('等待评估示例', body)
            self.assertNotIn('关闭示例', body)
            self.assertNotIn('状态示例', body)
            self.assertEqual(len(links), 2)
            self.assertNotIn('evil.invalid', str(links))

            # TelegramAdapter renders BOTH <pre> table AND <a href="..."> links cleanly!
            with patch('job_agent.notify.post', return_value={'ok': True}) as post:
                res = notify.send_one(
                    TelegramSettings(chat_id='fixture'),
                    title,
                    body,
                    durable=False,
                    resolve_secret=lambda _: 'token',
                    telegram_links=links,
                )
            self.assertTrue(res['success'])
            sent_payload = post.call_args.args[1]
            self.assertEqual(sent_payload['parse_mode'], 'HTML')
            self.assertIn('<pre>', sent_payload['text'])
            self.assertIn('</pre>', sent_payload['text'])
            self.assertIn('<a href="https://i.zhaopin.com/im?sessionId=sess_iv">', sent_payload['text'])
            self.assertIn('<a href="https://www.zhipin.com/web/geek/chat?id=abc123&amp;source=0">', sent_payload['text'])

    @forall(
        cases=40,
        seed=20261224,
        threads=st.lists(
            Strategy(
                lambda rng: {
                    'platform': rng.choice(['boss', 'zhilian', '51job', 'nowcoder']),
                    'category': rng.choice(['interview', 'resume_request', 'question', 'rejection', 'other']),
                    'replied': rng.choice([True, False]),
                    'age_days': rng.randint(0, 16),
                    'status_only': rng.choice([True, False]),
                    'trusted_url': rng.choice([True, False]),
                },
            ),
            min_size=2,
            max_size=6,
        ),
    )
    def test_pbt_unreplied_invariants_across_platforms_and_turns(self, threads):
        now = datetime(2026, 12, 23, 21, 0, tzinfo=self.tz)
        trusted_urls = {
            'boss': 'https://www.zhipin.com/web/geek/chat?id=ok1&source=0',
            'zhilian': 'https://i.zhaopin.com/im?sessionId=ok1',
            '51job': 'https://i.51job.com/userset/my_apply.php?type=sh',
            'nowcoder': 'https://www.nowcoder.com/users/notice/jobAssistant?id=1',
        }
        sample_bodies = {
            'interview': '方便明天下午来参加线下面试吗？',
            'resume_request': '方便发一份简历过来吗？',
            'question': '能接受苏州办公吗，目前在职嘛',
            'rejection': '抱歉，暂不完全匹配岗位情况。',
            'other': '您好',
        }
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'pbt.sqlite3') as store:
            expected_ids = set()
            for idx, t in enumerate(threads):
                plat = t['platform']
                status_only = t['status_only'] and plat == '51job'
                jid = store.upsert_job(
                    platform=plat,
                    platform_job_id=f'p{idx}',
                    company=f'示例公司{idx}',
                    title='AI应用开发工程师',
                )
                store.record_delivery(jid, status='sent')
                base_dt = now - timedelta(days=t['age_days'], hours=1)
                mid = f'c{idx}:1' if plat == 'boss' else f'm{idx}_1'
                store.add_reply(
                    jid,
                    message_id=mid,
                    direction='inbound',
                    body=sample_bodies[t['category']],
                    occurred_at=base_dt.isoformat(),
                    id_origin='application_status' if status_only else 'platform',
                    chat_url=trusted_urls[plat] if t['trusted_url'] else 'https://evil.invalid/chat',
                )
                store.connection.execute(
                    'UPDATE replies SET classification=? WHERE message_id=?',
                    (t['category'], mid),
                )
                if t['replied']:
                    out_mid = f'c{idx}:2' if plat == 'boss' else f'm{idx}_2'
                    store.add_reply(
                        jid,
                        message_id=out_mid,
                        direction='outbound',
                        body='好的，已收到',
                        occurred_at=(base_dt + timedelta(minutes=10)).isoformat(),
                    )
                max_age = 14 if t['category'] == 'interview' else self.config.notify.evening_report.unreplied_days
                if (
                    not status_only
                    and not t['replied']
                    and t['category'] in {'interview', 'resume_request', 'question'}
                    and t['age_days'] <= max_age
                ):
                    expected_ids.add(jid)

            snap = collect_daily_snapshot(store, self.config, now=now.timestamp())
            actual_ids = {item['job_id'] for item in snap['unreplied']}
            self.assertEqual(actual_ids, expected_ids)
            _, _, links = render_evening_report_with_links(snap, self.config)
            for item in snap['unreplied']:
                if item['chat_url']:
                    self.assertTrue(is_trusted_chat_url(item['platform'], item['chat_url']))
            for url in links.values():
                self.assertTrue(url.startswith('https://'))
                self.assertNotIn('evil.invalid', url)

    @forall(
        cases=40,
        seed=20261225,
        lead=st.sampled_from(['能接受单休', '目前在苏州', '期望薪资多少', '最快什么时候到岗', '有大模型落地经验']),
        particle=st.sampled_from(['吗', '么', '呢', '嘛']),
        punct=st.sampled_from(['', '，能随时到岗嘛', '？', '?', '。', ' ']),
    )
    def test_pbt_chinese_question_particles_never_drop_to_other(self, lead, particle, punct):
        body = f'{lead}{particle}{punct}'
        res = classify(body, self.config.scoring, use_model=False)
        self.assertEqual(res['category'], 'question', msg=body)
        self.assertEqual(effective_category({'body': body, 'classification': 'other'}), 'question', msg=body)

    def test_shared_architecture_invariants_across_modules(self):
        from job_agent.monitor.notifications import poll_replies
        from job_agent.monitor.overdue import candidates as overdue_candidates
        from job_agent.platforms import greeting as greeting_mod
        from job_agent.platforms.boss import pages as boss_pages
        from job_agent.platforms.liepin import pages as liepin_pages
        from job_agent.platforms.zhilian import pages as zhilian_pages
        from job_agent.platforms.spec import PLATFORMS, SPECS

        # Single canonical utf16_length implementation across all platforms
        self.assertIs(boss_pages.utf16_length, greeting_mod.utf16_length)
        self.assertIs(liepin_pages.utf16_length, greeting_mod.utf16_length)
        self.assertIs(zhilian_pages.utf16_length, greeting_mod.utf16_length)

        # Declarative platform hosts exist for every platform
        for name in PLATFORMS:
            spec = SPECS[name]
            self.assertTrue(spec.session_hosts, msg=f'missing session_hosts for {name}')
            host = (spec.chat_hosts or spec.session_hosts)[0]
            self.assertTrue(is_trusted_chat_url(name, f'https://{host}/chat'))
            self.assertFalse(is_trusted_chat_url(name, f'http://{host}/chat'))
            self.assertFalse(is_trusted_chat_url(name, 'https://evil.invalid/chat'))

        # Unified effective_category works identically in live Telegram push & morning overdue digest
        now = datetime.now(self.tz)
        with Store(self.db_path) as store:
            jid = store.upsert_job(platform='boss', platform_job_id='arch1', company='统一架构示例', title='AI应用开发')
            store.record_delivery(jid, status='sent')
            store.add_reply(
                jid,
                message_id='conv_arch:1',
                direction='inbound',
                body='能接受单休吗，能随时到岗吗，目前在苏州嘛',
                occurred_at=(now - timedelta(minutes=15)).isoformat(),
                chat_url='https://www.zhipin.com/web/geek/chat?id=arch1&source=0',
            )
            store.connection.execute("UPDATE replies SET classification='other' WHERE message_id='conv_arch:1'")
            with patch('job_agent.notify.secret', return_value='fixture'), \
                    patch('job_agent.notify.send_one', return_value={'success': True}) as send:
                res = poll_replies(store, self.config)
            self.assertEqual(res['sent'], 1)
            self.assertIn('HR 提问', send.call_args.args[1])

            rows = store.list_replies()
            next_day = now + timedelta(days=1)
            due = list(overdue_candidates(rows, {'conv_arch': '1'}, next_day))
            self.assertEqual(len(due), 1)
            self.assertEqual(due[0][1]['classification'], 'question')
