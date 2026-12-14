"""Offline acceptance for burst replies, deterministic JD context and rolling rounds."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.config.daily import DailySettings
from job_agent.monitor.notifications import poll_replies
from job_agent.service import daily
from job_agent.store import Store


class BurstTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1', TEST_TOKEN='synthetic')
        env.start()
        self.addCleanup(env.stop)
        self.store = Store()
        self.addCleanup(lambda: self.store.close())
        self.config = Settings.model_validate({'notify': {'enabled': True, 'channels': {
            'tg': {'type': 'telegram', 'enabled': True, 'chat_id': 'synthetic', 'bot_token_env': 'TEST_TOKEN'}}}})
        self.job = self.store.upsert_job(platform='boss', platform_job_id='burst', company='示例公司',
            title='AI工程师', salary='15-25K', city='杭州', jd='负责 Agent 与 RAG 开发。周末双休，五险一金')
        self.store.record_delivery(self.job, status='sent')

    def replies(self, categories=('other', 'other', 'other'), body=None):
        stamp = datetime.now(timezone.utc)
        for i, category in enumerate(categories):
            self.store.add_reply(self.job, message_id='burst:' + str(i), direction='inbound',
                body=body or '消息' + str(i), occurred_at=(stamp + timedelta(seconds=i)).isoformat())
            self.store.connection.execute('UPDATE replies SET classification=? WHERE message_id=?',
                                          (category, 'burst:' + str(i)))

    def poll(self, success=True):
        with patch('job_agent.notify.send_one', return_value={'success': success, 'error_code': '' if success else 'api_error'}) as send:
            result = poll_replies(self.store, self.config)
        return result, send

    def test_intent_badges_and_mobile_context(self):
        self.store.connection.execute('UPDATE jobs SET jd=?, experience=?, education=? WHERE id=?',
            ('负责 Agent 与 RAG 开发，' + '知识库检索与问答服务。' * 20, '3年', '本科', self.job))
        labels = {'resume_request': '📄 HR 要简历', 'question': '💬 HR 提问',
                  'rejection': '🚫 暂不合适', 'interview': '🎯 面试邀约（待确认）',
                  'other': '💬 HR 回复'}
        for category, label in labels.items():
            with self.subTest(category=category):
                self.store.connection.execute('DELETE FROM notifications')
                self.store.connection.execute('DELETE FROM interview_invitations')
                self.store.connection.execute('DELETE FROM replies')
                self.replies((category,))
                self.config.notify.draft_reply = True
                with patch('job_agent.service.draft_reply.suggest', return_value={'text': '好的'}) as draft:
                    _, send = self.poll()
                title, body = send.call_args.args[1:3]
                self.assertIn(label, title)
                self.assertNotIn('```', body)
                self.assertNotIn('示例公司', body)
                self.assertNotIn('AI工程师', body)
                summary, content = body.split('\n\nHR 回复：\n', 1)
                self.assertLessEqual(len(summary.splitlines()), 2)
                self.assertRegex(summary.splitlines()[0], r'^BOSS · 杭州 · 15-25K · 双休待确认 · \d{2}-\d{2} \d{2}:\d{2}$')
                self.assertTrue(content.startswith('消息0'))
                if category == 'rejection':
                    draft.assert_not_called()
                    self.assertNotIn('建议回复', body)
                    self.assertNotIn('岗位要点', body)
                else:
                    self.assertIn('要求：3年 / 本科', summary)
                    self.assertTrue(content.startswith('消息0\n\n建议回复（未发送）：\n好的'))
                    self.assertIn('岗位要点', content)
                if category == 'interview':
                    self.assertIn('形式：待确认 · 需本人决定是否接受。', summary)
                    self.assertNotIn('unknown', body)

    def test_rest_and_salary_reach_notification(self):
        for category, jd, salary, expected in [
            ('other', '', '1.5-2.2万', '双休待确认'),
            ('other', '双休，14薪', '1.5-2.2万', '双休'),
            ('rejection', '大小周，13-15薪', '1.5-2.2万', '大小周'),
            ('other', '双休', '15-20K·13薪', '双休'),
        ]:
            with self.subTest(category=category, jd=jd):
                self.store.connection.execute('DELETE FROM notifications')
                self.store.connection.execute('DELETE FROM replies')
                self.store.connection.execute('UPDATE jobs SET jd=?, salary=? WHERE id=?',
                                              (jd, salary, self.job))
                self.replies((category,))
                _, send = self.poll()
                body = send.call_args.args[2]
                self.assertIn(f' · {expected} · ', body)
                if '14薪' in jd:
                    self.assertIn('1.5-2.2万（14薪）', body)
                if '13-15薪' in jd:
                    self.assertIn('1.5-2.2万（13-15薪）', body)
                if '13薪' in salary:
                    self.assertEqual(body.count('13薪'), 1)

    def test_interview_forms_are_localized(self):
        from job_agent.store.signals import save_classification
        for form, label in [('online', '线上'), ('onsite', '线下'), ('phone', '电话'), ('unknown', '待确认')]:
            with self.subTest(form=form):
                self.store.connection.execute('DELETE FROM notifications')
                self.store.connection.execute('DELETE FROM interview_invitations')
                self.store.connection.execute('DELETE FROM replies')
                self.replies(('interview',))
                reply = self.store.list_replies()[0]
                save_classification(self.store, reply['id'], dict(category='interview', confidence=.95,
                    source='rule', time_text='明天', form=form))
                _, send = self.poll()
                self.assertIn('形式：' + label, send.call_args.args[2])

    def test_burst_and_second_poll(self):
        self.replies()
        result, send = self.poll()
        self.assertEqual(result['sent'], 1)
        send.assert_called_once()
        body = send.call_args.args[2]
        for text in ('消息0', '消息1', '消息2', '15-25K', '杭州', '岗位要点', 'HR 回复：\n'):
            self.assertIn(text, body)
        self.assertEqual([n['status'] for n in self.store.notifications()], ['sent'] * 3)
        self.assertEqual(self.poll()[0]['sent'], 0)

    def test_failure_retries_whole_burst(self):
        self.replies()
        result, send = self.poll(False)
        self.assertEqual(result['failed'], 1)
        self.assertFalse(any(n['status'] == 'sent' for n in self.store.notifications()))
        first_body = send.call_args.args[2]
        self.store.close()
        self.store = Store()
        result, send = self.poll()
        self.assertEqual(result['sent'], 1)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], first_body)
        self.assertEqual([n['status'] for n in self.store.notifications()], ['sent'] * 3)
        self.assertEqual(self.poll()[0]['sent'], 0)

    def test_priority_escalation(self):
        self.replies(('other', 'interview'))
        _, send = self.poll()
        send.assert_called_once()
        self.assertIn('🎯 面试邀约（待确认）', send.call_args.args[1])

    def test_partial_chunks_finish_before_member_receipts(self):
        self.replies(body='长消息' * 650)
        outcomes = iter([True, False, True, True, True, True])
        with patch('job_agent.notify.send_one', side_effect=lambda *a, **k: {'success': next(outcomes)}):
            poll_replies(self.store, self.config)
        before = self.store.notifications()
        self.assertEqual(sum(n['status'] == 'failed' for n in before), 1)
        self.assertFalse(any(n['error'].startswith('merged_into:') for n in before))
        result, send = self.poll()
        self.assertEqual(result['sent'], 1)
        send.assert_called_once()
        self.assertTrue(all(n['status'] == 'sent' for n in self.store.notifications()))
        self.assertEqual(self.poll()[0]['sent'], 0)

    def test_four_platforms_stay_separate(self):
        self.config.engine.monitor.platforms = ['boss', 'zhilian', '51job', 'nowcoder']
        for platform in ('boss', 'zhilian', '51job', 'nowcoder'):
            self.job = self.store.upsert_job(platform=platform, platform_job_id='four', company='公司', title='岗位')
            self.store.record_delivery(self.job, status='sent')
            self.replies()
        result, send = self.poll()
        self.assertEqual(result['sent'], 4)
        self.assertEqual(send.call_count, 4)
        self.assertEqual(len(self.store.notifications()), 12)
        self.assertEqual(self.poll()[0]['sent'], 0)

    def test_channels_have_independent_existing_receipts(self):
        self.replies(('other',))
        self.poll()
        self.store.add_reply(self.job, message_id='new', direction='inbound', body='新增回复',
                             occurred_at=datetime.now(timezone.utc).isoformat())
        self.config.notify.channels['second'] = self.config.notify.channels['tg'].model_copy()
        self.config.notify.draft_reply = True
        with patch('job_agent.service.draft_reply.suggest', return_value={'text': '草稿'}) as draft:
            result, send = self.poll()
        self.assertEqual(result['sent'], 2)
        bodies = [call.args[2] for call in send.call_args_list]
        self.assertEqual(sum('消息0' in body for body in bodies), 1)
        self.assertEqual(sum('新增回复' in body for body in bodies), 2)
        self.assertEqual(draft.call_count, 2)  # One singleton and one independent burst.
        self.assertEqual(self.poll()[0]['sent'], 0)

    def test_status_changes_do_not_merge(self):
        self.job = self.store.upsert_job(platform='51job', platform_job_id='status', company='公司', title='岗位')
        self.store.record_delivery(self.job, status='sent')
        self.replies()
        for status in ('邀面试', '不合适'):
            self.store.add_reply(self.job, message_id='status:' + status, direction='inbound',
                                 body=status, id_origin='application_status')
        result, send = self.poll()
        self.assertEqual(result['sent'], 3)
        self.assertEqual(sum('📋 51job 状态' in call.args[1] for call in send.call_args_list), 2)

    def test_merged_draft_uses_all_messages_once(self):
        self.replies()
        self.config.notify.draft_reply = True
        self.config.notify.channels['second'] = self.config.notify.channels['tg'].model_copy()
        with patch('job_agent.service.draft_reply.suggest', return_value={'text': '草稿'}) as draft:
            result, send = self.poll()
        self.assertEqual(result['sent'], 2)
        draft.assert_called_once()
        for i in range(3):
            self.assertIn('消息' + str(i), draft.call_args.args[1]['body'])
        self.assertTrue(all('草稿' in call.args[2] for call in send.call_args_list))


class ContextTests(unittest.TestCase):
    def test_metadata_and_signals(self):
        from job_agent.monitor.job_context import job_context_rows
        rows = dict(job_context_rows({'salary': '15-25K', 'city': '杭州', 'experience': '3年',
            'education': '本科', 'jd': '岗位职责：\n1. 负责 Agent RAG Python 开发\n周末双休，大小周，弹性打卡，远程办公，五险一金'}))
        self.assertEqual(rows['薪资'], '15-25K')
        self.assertEqual(rows['城市'], '杭州')
        self.assertEqual(rows['要求'], '3年 / 本科')
        self.assertEqual(rows['是否双休'], '不确定')
        for signal in ('弹性工作', '远程办公', '五险一金'):
            self.assertIn(signal, rows['作息/福利'])
        for signal in ('Agent', 'RAG', 'Python', '负责'):
            self.assertIn(signal, rows['岗位要点'])
        self.assertNotIn('岗位职责', rows['岗位要点'])

    def test_empty_and_unspecified(self):
        from job_agent.monitor.job_context import job_context_rows
        for jd in ('', '负责业务开发', '弹性工作，五险一金'):
            with self.subTest(jd=jd):
                self.assertEqual(dict(job_context_rows({'jd': jd}))['是否双休'], '不确定')

    def test_rest_day_categories(self):
        from job_agent.monitor.job_context import job_context_rows
        for jd, expected in [('周末双休', '双休'), ('大小周', '大小周'),
                             ('每周单休', '单休'), ('排班轮休', '排班/轮休')]:
            with self.subTest(jd=jd):
                self.assertEqual(dict(job_context_rows({'jd': jd}))['是否双休'], expected)

    def test_salary_structure_from_jd(self):
        from job_agent.monitor.job_context import job_context_rows
        for cue, expected in [('14薪', '14薪'), ('13-15薪', '13-15薪'),
                              ('14~16薪', '14~16薪'), ('年底双薪', '13薪'),
                              ('13个月薪资', '13薪'), ('14个月工资', '14薪')]:
            with self.subTest(cue=cue):
                rows = dict(job_context_rows({'salary': '1.5-2.2万', 'jd': cue}))
                self.assertEqual(rows['薪资'], f'1.5-2.2万（{expected}）')
        self.assertEqual(dict(job_context_rows({'jd': '待遇14薪'}))['薪资结构'], '14薪')
        self.assertEqual(dict(job_context_rows({'salary': '1.5-2.2万', 'jd': '年终奖'}))['薪资'], '1.5-2.2万')

    def test_salary_structure_already_in_salary(self):
        from job_agent.monitor.job_context import job_context_rows
        rows = dict(job_context_rows({'salary': '15-20K·13薪', 'jd': '13薪'}))
        self.assertEqual(rows['薪资'], '15-20K·13薪')
        self.assertNotIn('薪资结构', rows)


class RollingDailyTests(unittest.TestCase):
    def test_same_day_rounds(self):
        for continuous in (False, True):
            with self.subTest(continuous=continuous), tempfile.TemporaryDirectory() as home, \
                 patch.dict(os.environ, JOB_AGENT_HOME=home, JOB_AGENT_TESTING='1'), \
                 patch.object(daily, 'wait_until_active'), patch.object(daily, 'active', return_value=True):
                cfg = Settings(daily={'enabled': True, 'continuous': continuous, 'collect_enabled': False})
                cfg.notify.enabled = False
                first = daily.daily_once(config=cfg, scheduled=True)
                second = daily.daily_once(config=cfg, scheduled=True)
                self.assertEqual(first['status'], 'completed')
                self.assertEqual(bool(second.get('already_completed')), not continuous)
                if continuous:
                    self.assertNotEqual(first['run_id'], second['run_id'])
                    self.assertFalse(second['resumed'])

    def test_continuous_is_strict_opt_in(self):
        self.assertFalse(DailySettings().continuous)
        with self.assertRaises(ValueError):
            DailySettings(continuous='true')

    def test_continuous_collects_and_probes_again(self):
        with tempfile.TemporaryDirectory() as home, \
             patch.dict(os.environ, JOB_AGENT_HOME=home, JOB_AGENT_TESTING='1'), \
             patch.object(daily, 'wait_until_active'), patch.object(daily, 'active', return_value=True), \
             patch('job_agent.service.safety.try_auto_resume_paused_platforms', return_value={}) as probe:
            cfg = Settings(daily={'enabled': True, 'continuous': True}, engine={'dry_run': False})
            cfg.notify.enabled = False
            with patch('job_agent.collect.runtime.collect_once', return_value={'platforms': {}}) as collect:
                first = daily.daily_once(config=cfg, scheduled=True)
                second = daily.daily_once(config=cfg, scheduled=True)
            self.assertEqual(first['status'], 'completed')
            self.assertEqual(second['status'], 'completed')
            self.assertEqual(collect.call_count, 2)
            self.assertEqual(probe.call_count, 2)
            self.assertFalse(second['resumed'])

    def test_manual_round_honors_continuous_too(self):
        with tempfile.TemporaryDirectory() as home, \
             patch.dict(os.environ, JOB_AGENT_HOME=home, JOB_AGENT_TESTING='1'):
            cfg = Settings(daily={'enabled': True, 'continuous': True, 'collect_enabled': False})
            cfg.notify.enabled = False
            first = daily.daily_once(config=cfg)
            second = daily.daily_once(config=cfg)
            self.assertNotEqual(first['run_id'], second['run_id'])
            self.assertFalse(second['resumed'])
