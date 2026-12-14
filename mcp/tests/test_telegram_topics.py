"""Offline topic policy contracts with real local outboxes, never Telegram I/O."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings, NotifySettings
from job_agent.notify import send_one, SendError
from job_agent.notification_topics import classify, entry_topic
from job_agent.ops.controller import Controller, enqueue, drain, run_check
from job_agent.store import Store

TOPICS = ['reply','reply_reminder','delivery_summary','user_action','alert','ops','daily_other','s_tier_digest']


class TelegramTopicsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=self.tmp.name)
        env.start(); self.addCleanup(env.stop)
        self.config = Settings(notify={'enabled':True, 'channels':{
            'tg':{'type':'telegram','enabled':True,'chat_id':'fixture'}}})
        self.channel = self.config.notify.channels['tg']
        self.store = Store(Path(self.tmp.name)/'jobs.sqlite3')
        self.addCleanup(self.store.close)

    def test_default_all_topics_and_invalid_values(self):
        self.assertEqual(NotifySettings().telegram_topics, TOPICS)
        self.assertEqual(classify('digest'), 's_tier_digest')
        with self.assertRaises(ValueError): NotifySettings(telegram_topics=['typo'])
        with self.assertRaises(ValueError): NotifySettings(telegram_topics='reply')

    def test_every_topic_filtered_and_allowed_durable(self):
        for topic in TOPICS:
            for selected in ([], [topic]):
                with self.subTest(topic=topic, selected=selected), patch('job_agent.notify._attempts', return_value={'success':True}) as transport, patch('job_agent.notify.channel_identity', return_value='fixture'):
                    self.config.notify.telegram_topics = selected
                    result = send_one(self.channel, topic, 'fixture', topic=topic,
                                      notify_settings=self.config.notify, dedupe_key=topic+str(selected))
                    self.assertTrue(result['success'])
                    self.assertEqual(transport.call_count, int(bool(selected)))
                    rows = [r for r in self.store.notifications() if r['title']==topic]
                    self.assertEqual(rows[-1]['status'], 'sent')
                    self.assertEqual(entry_topic(rows[-1]), topic)
                    self.assertEqual(self.store.notifications(pending=True), [])

    def test_default_sends_and_webhook_unaffected(self):
        from job_agent.config import WebhookSettings
        with patch('job_agent.notify._attempts', return_value={'success':True}) as transport, patch('job_agent.notify.channel_identity', return_value='fixture'):
            for topic in TOPICS:
                send_one(self.channel, topic, '', topic=topic, notify_settings=self.config.notify)
            self.config.notify.telegram_topics = []
            send_one(WebhookSettings(type='webhook', format='generic', url_env='TEST_WEBHOOK'),
                     'fixture', '', topic='alert', notify_settings=self.config.notify)
            self.assertEqual(transport.call_count, len(TOPICS)+1)

    def test_ops_queue_all_topics_and_no_unsent(self):
        from job_agent.ops.check import collect
        self.config.notify.telegram_topics = ['reply','reply_reminder','delivery_summary','user_action']
        sender = Mock(return_value={'success':True})
        for topic in TOPICS:
            enqueue(self.store, self.config, topic, topic, 'fixture', topic=topic)
        drain(self.store, self.config, sender=sender)
        self.assertEqual(sender.call_count, 4)
        self.assertEqual(self.store.notifications(pending=True), [])
        self.assertEqual(collect(self.store, self.config, Path(self.tmp.name), 1796045400)['unsent_notifications'], 0)
        suppressed = [r for r in self.store.notifications() if r['error']=='telegram_topic_suppressed']
        self.assertEqual({entry_topic(r) for r in suppressed}, {'alert','ops','daily_other','s_tier_digest'})
        drain(self.store, self.config, sender=sender)
        self.assertEqual(sender.call_count, 4)

    def test_existing_failed_rows_filtered_on_retry(self):
        self.config.notify.telegram_topics = []
        ident = self.store.enqueue_notification('ops:old','tg','old','fixture',kind='ops')
        self.store.notification_result(ident, False, 'transport')
        sender = Mock()
        drain(self.store, self.config, sender=sender)
        sender.assert_not_called()
        self.assertEqual(self.store.notifications()[0]['status'], 'sent')

    def test_generic_user_classification_and_content(self):
        for code in self.config.ops.rules.user_required:
            self.assertEqual(classify('user', '', '原因码：'+code), 'user_action')
        for text in ('短信登录','扫码登录','请输入验证码'):
            self.assertEqual(classify('user', '', text), 'user_action')
        self.assertEqual(classify('user', '', 'page_timeout'), 'alert')
        self.assertEqual(classify('user', '', 'custom_login', user_required=['custom_*']), 'user_action')
        self.assertEqual(classify('user', '', 'login_required', user_required=[]), 'alert')
        self.assertEqual(classify('user', '', 'not_login_required_suffix'), 'alert')
        self.config.notify.telegram_topics = ['user_action']
        with patch('job_agent.notify._attempts', return_value={'success':True}) as transport, patch('job_agent.notify.channel_identity', return_value='fixture'):
            for text in ('page_timeout','login_required','短信','扫码','验证码'):
                send_one(self.channel, '告警', text, notify_settings=self.config.notify)
            self.assertEqual(transport.call_count, 4)
        self.assertEqual({entry_topic(r) for r in self.store.notifications()}, {'alert','user_action'})

    def test_failed_twice_needs_deep_without_user_notification(self):
        controller = Controller(self.store, self.config, Path(self.tmp.name), github=Mock())
        item = {'finding':{'fingerprint':'fixture','reason_code':'page_timeout'}}
        controller.fail(item, 1, 'fixture')
        self.assertEqual(self.store.notifications(), [])
        controller.fail(item, 2, 'fixture')
        self.assertEqual(item['owner'], 'codex-deep')
        self.assertEqual(self.store.notifications(), [])

    def test_evening_funnel_separate_from_ops(self):
        # 21:30 UTC; report remains fully local, only the funnel reaches delivery topic.
        self.config.engine.timezone = 'UTC'
        run_check(self.store, self.config, Path(self.tmp.name), 1796074200)
        rows = self.store.notifications()
        self.assertEqual([entry_topic(r) for r in rows], ['ops','delivery_summary'])
        self.assertIn('投递', rows[1]['body'])
        self.assertNotIn('未送达通知', rows[1]['body'])

    def test_receipt_metadata_keeps_topic_and_legacy_fallback(self):
        self.store.save_alert_receipt('fixture','tg',{'platform':'boss'})
        row = self.store.notifications()[0]
        self.assertEqual(json.loads(row['receipt'])['topic'], 'alert')
        self.store.connection.execute("UPDATE notifications SET receipt='{}'")
        self.assertEqual(entry_topic(self.store.notifications()[0]), 'alert')

    def test_real_reply_producer_keeps_local_receipt_when_filtered(self):
        from datetime import datetime, timezone
        from job_agent.monitor.notifications import poll_replies
        job = self.store.upsert_job(platform='boss', platform_job_id='fixture', company='示例', title='岗位')
        self.store.record_delivery(job, status='sent')
        self.store.add_reply(job, message_id='fixture', direction='inbound', body='你好',
                             occurred_at=datetime.now(timezone.utc).isoformat())
        self.config.notify.telegram_topics = []
        with patch('job_agent.notify._attempts') as transport:
            poll_replies(self.store, self.config)
            transport.assert_not_called()
        row = next(r for r in self.store.notifications() if r['kind']=='reply')
        self.assertEqual(row['status'], 'sent')
        self.assertEqual(entry_topic(row), 'reply')
        self.assertIn('你好', row['body'])
        self.assertEqual(row['error'], 'telegram_topic_suppressed')
        self.assertEqual(row['attempts'], 0)
        self.config.notify.telegram_topics = ['reply']
        with patch('job_agent.notify._attempts') as transport:
            self.assertEqual(poll_replies(self.store, self.config)['skipped'], 1)
            transport.assert_not_called()

    def test_daily_producers_and_retry_drain_route_topics(self):
        from job_agent.service.daily import send_summary, queue_summary
        from job_agent.service.deliver import drain_daily_notifications, notification_channels, drain_notifications
        self.config.notify.telegram_topics = ['delivery_summary']
        with patch('job_agent.notify._attempts', return_value={'success':True}) as transport:
            for title in ('🔎 采集结果', '⚠️ job-agent 投递告警', '📮 每日投递'):
                send_summary(self.store, {'run_id':title}, self.config, title, 'fixture')
            self.assertEqual(transport.call_count, 1)
            for title in ('🔎 采集结果', '📮 每日投递'):
                queue_summary(self.store, {'run_id':'retry:'+title}, self.config, title, 'fixture')
            drain_daily_notifications(self.store, self.config)
            self.assertEqual(transport.call_count, 2)
        self.assertEqual(self.store.notifications(pending=True), [])
        channel = next(iter(notification_channels(self.config)))
        # An excluded followup result is terminal even before its batch is ready.
        self.store.enqueue_notification('followup:fixture', channel, '跟进结果', 'fixture', kind='delivery', topic='daily_other')
        with patch('job_agent.notify._attempts') as transport:
            drain_notifications(self.store, self.config)
            transport.assert_not_called()
        self.assertEqual(self.store.notifications(pending=True), [])

    def test_user_backlog_filtered_even_with_future_retry(self):
        self.config.notify.telegram_topics = ['reply']
        ident = self.store.enqueue_notification('user:old', 'fixture', '运行告警', 'fixture', topic='alert')
        self.store.notification_result(ident, False, 'missing_secret', next_retry_at=1e30)
        with patch('job_agent.notify.channel_identity', return_value='fixture'), patch('job_agent.notify._attempts', return_value={'success':True}) as transport:
            send_one(self.channel, 'HR 回复', 'fixture', topic='reply', notify_settings=self.config.notify)
            self.assertEqual(transport.call_count, 1)
        self.assertEqual(self.store.notifications(pending=True), [])
        self.assertTrue(all(r['status']=='sent' for r in self.store.notifications()))

    def test_suppression_needs_no_secret_and_queue_only_does_not_defer(self):
        self.config.notify.telegram_topics = []
        with patch('job_agent.notify.secret', side_effect=SendError('missing_secret')), patch('job_agent.notify._attempts') as transport:
            result = send_one(self.channel, '告警', 'fixture', queue_only=True, notify_settings=self.config.notify)
            self.assertEqual(result, {'success':True,'suppressed':True})
            transport.assert_not_called()
        self.assertEqual(self.store.notifications()[0]['status'], 'sent')

    def test_settings_preview_confirm_and_readback(self):
        from job_agent.service.settings import update_settings, get_settings
        selected = ['reply','reply_reminder','delivery_summary','user_action']
        change = {'notify.telegram_topics':selected}
        preview = update_settings(change)
        self.assertFalse(preview.get('changed',False))
        update_settings(change, confirm=True, reason='offline topic test')
        self.assertEqual(get_settings('notify.telegram_topics')['settings'], selected)
