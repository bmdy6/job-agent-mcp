"""Synthetic v7 cursor recovery and privacy-safe read projections, no network."""
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.monitor.delta import ConversationCursor
from job_agent.platforms.base import ConversationSummary
from job_agent.store import Store


class CatchupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=str(self.home))
        env.start(); self.addCleanup(env.stop)
        self.store = Store()
        self.addCleanup(self.store.close)
        self.now = time.time()

    def seed(self, platform='maimai', cid='42', mid='9', unread=1, age=60):
        summary = ConversationSummary(cid, mid, unread, self.now-age)
        self.store.save_monitor_conversations(platform, self.now-30, [summary])
        return summary

    def reply(self, platform='maimai', message='42:9', direction='inbound'):
        job = self.store.upsert_job(platform=platform, platform_job_id='synthetic')
        return self.store.add_reply(job, message_id=message, direction=direction,
            occurred_at=datetime.fromtimestamp(self.now-60, timezone.utc).isoformat(), body='synthetic reply')

    def test_legacy_unread_restores_window_and_discards_untrusted_pagination_stop(self):
        for platform in ('maimai', 'nowcoder', 'boss', 'zhilian'):
            with self.subTest(platform=platform):
                summary = self.seed(platform)
                cursor = ConversationCursor(self.store, platform, 168)
                self.assertTrue(cursor.select(summary))
                self.assertLessEqual(cursor.since, self.now-167*3600)
                self.assertNotIn('42', cursor.previous)

    def test_catchup_targets_only_missing_recent_messages_and_preserves_receipts(self):
        from job_agent.monitor.catchup import catchup
        self.seed()
        self.seed(cid='stored', mid='10', unread=0)
        self.reply(message='stored:10')
        self.seed(cid='old', mid='11', age=200*3600)
        self.seed(cid='unknown', mid='12', age=0)
        self.store.connection.execute("UPDATE monitor_conversations SET last_time=NULL WHERE conversation_id='unknown'")
        self.seed('boss')
        receipt = self.store.enqueue_notification('synthetic-sent', 'tg', '', '', kind='reply', status='sent')
        before = self.store.notifications()
        dry = catchup(platform='maimai', hours=168, dry_run=True)
        self.assertEqual(dry['platforms']['maimai']['candidates'], 1)
        self.assertEqual(self.store.monitor_conversations('maimai')['42']['last_message_id'], '9')
        result = catchup(platform='maimai', hours=168)
        self.assertEqual(result['platforms']['maimai']['reset'], 1)
        self.assertNotIn('42', self.store.monitor_conversations('maimai'))
        self.assertIn('stored', self.store.monitor_conversations('maimai'))
        self.assertIn('42', self.store.monitor_conversations('boss'))
        self.assertLessEqual(self.store.monitor_baseline('maimai'), self.now-167*3600)
        self.assertEqual(self.store.notifications(), before)
        self.assertEqual(self.store.notifications()[0]['id'], receipt)
        self.assertEqual(catchup(platform='maimai')['platforms']['maimai']['reset'], 0)
        self.assertEqual(self.store.schema_version, 7)

    def test_catchup_honors_platform_and_poll_locks(self):
        from job_agent.monitor.catchup import catchup
        from job_agent.browser.platform_lock import platform_lock
        import fcntl
        self.seed()
        with platform_lock('maimai'):
            self.assertEqual(catchup(platform='maimai')['platforms']['maimai']['status'], 'platform_busy')
        with (self.home/'monitor.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(catchup(platform='maimai')['busy'])
        self.assertIn('42', self.store.monitor_conversations('maimai'))

    def test_cli_dry_run_and_unnotified_reads_are_local(self):
        from job_agent.cli import main
        self.seed()
        self.reply()
        self.seed(cid='missing')
        (self.home/'config.yaml').write_text('engine:\n  monitor:\n    platforms: [maimai, boss]\n    platform_overrides: {boss: {enabled: false}}\n')
        with patch('job_agent.monitor.runtime.create_browser', side_effect=AssertionError('no browser')), \
             patch('job_agent.notify.send_one', side_effect=AssertionError('no notifications')):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(['monitor', 'catchup', '--dry-run']), 0)
            self.assertEqual(set(json.loads(out.getvalue())['platforms']), {'maimai'})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(['command', 'replies', '--unnotified', '--json']), 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data['items'][0]['monitor_tag'], 'unnotified')
            self.assertEqual(data['monitored_summary']['maimai']['pending_catchup'], 1)
            self.assertNotIn('synthetic reply', out.getvalue())
        self.assertFalse((self.home/'logs').exists())

    def test_tags_handle_suppression_merges_partial_chunks_and_platform_identity(self):
        from job_agent.service.read_tools import replies
        from job_agent.monitor.receipts import digest
        for platform, mid in [('maimai','42:9'), ('boss','42:9'), ('maimai','s:1'),
                              ('maimai','m:1'), ('maimai','p:1'), ('maimai','o:1')]:
            self.reply(platform, mid, 'outbound' if mid=='o:1' else 'inbound')
        def notify(mid, status='sent', error='', part=0):
            key = 'reply:reply:'+digest('maimai',mid)+f':{part}:tg'
            ident = self.store.enqueue_notification(key, 'tg', '', '', kind='reply')
            if status != 'pending': self.store.notification_result(ident, status=='sent', error)
        notify('42:9')
        notify('s:1', error='telegram_topic_suppressed')
        notify('m:1', error='merged_into:1')
        notify('p:1'); notify('p:1', status='pending', part=1)
        self.seed()
        data = replies()
        tags = {(r['platform'], r['id']): r['monitor_tag'] for r in data['items']}
        rows = self.store.list_replies()
        actual = {(r['platform'], r['message_id']): tags[(r['platform'], r['id'])] for r in rows if r['direction']=='inbound'}
        self.assertEqual(actual, {('maimai','42:9'):'notified', ('boss','42:9'):'unnotified',
            ('maimai','s:1'):'suppressed', ('maimai','m:1'):'suppressed', ('maimai','p:1'):'unnotified'})
        self.assertEqual(data['monitored_summary']['maimai']['notified'], 1)
        self.assertEqual(data['monitored_summary']['maimai']['ingested'], 4)
        self.assertEqual(data['monitored_summary']['maimai']['pending_catchup'], 0)
        self.assertEqual(len(replies(unnotified=True)['items']), 2)

    def test_maimai_recovery_reads_older_pages_and_notifies_each_new_identity_once(self):
        from job_agent.browser.base import FakePage, FakeSpace
        from job_agent.monitor.notifications import poll_replies
        from job_agent.monitor.repository import ingest
        from job_agent.platforms.maimai.replies import ReplySource
        from test_maimai_replies import ROW, MESSAGE
        summary = self.seed(mid='20')
        row = {**ROW, 'latest_dialog': {'id':20}, 'status_timestamp':summary.last_time}
        newest = [{**MESSAGE, 'id':i, 'crtimestamp':summary.last_time-(20-i)} for i in range(20,10,-1)]
        older = [{**MESSAGE, 'id':i, 'crtimestamp':summary.last_time-(20-i)} for i in range(10,8,-1)]
        page = FakePage('synthetic')
        from unittest.mock import Mock
        page.evaluate = Mock(side_effect=[{'observed':True},
            {'status':200, 'result':'ok', 'messages':[row], 'count':1, 'hasmore':0},
            {'status':200, 'result':'ok', 'dialogues':newest},
            {'status':200, 'result':'ok', 'dialogues':older}])
        cursor = ConversationCursor(self.store, 'maimai', 168)
        events = ReplySource().fetch(FakeSpace('synthetic', pages=[page]), since=cursor.since, cursor=cursor)
        self.assertEqual(len(events), 12)
        self.assertEqual(page.evaluate.call_count, 4)
        self.assertTrue(page.closed)
        self.assertEqual(ingest(self.store, 'maimai', events, cursor=cursor), 12)
        self.assertEqual(ingest(self.store, 'maimai', events), 0)
        self.assertEqual(ConversationCursor(self.store, 'maimai', 168).catchup, {})
        config = Settings.model_validate({'notify':{'enabled':True, 'channels':{
            'hook':{'type':'webhook', 'enabled':True, 'url_env':'SYNTHETIC_HOOK'}}},
            'engine':{'monitor':{'platforms':['maimai'], 'backfill_hours':168}}})
        with patch.dict(os.environ, SYNTHETIC_HOOK='https://example.invalid/user'), \
             patch('job_agent.notify.post', return_value={'ok':True}) as post:
            self.assertEqual(poll_replies(self.store, config)['sent'], 1)
            before = self.store.notifications()
            self.assertEqual(ingest(self.store, 'maimai', events), 0)
            self.assertEqual(poll_replies(self.store, config)['sent'], 0)
            self.assertEqual(self.store.notifications(), before)
            post.assert_called_once()

    def test_missing_window_excludes_empty_future_old_and_acknowledged_id(self):
        self.seed(mid='0')
        self.seed(cid='future', age=-3600)
        self.seed(cid='old', age=200*3600)
        self.seed(cid='done', mid='12')
        self.reply(message='done:12')
        self.assertEqual(self.store.monitor_missing_conversations('maimai', 168), {})
        self.assertEqual(ConversationCursor(self.store, 'maimai', 168).catchup, {})

    def test_read_only_commands_do_not_mutate_business_tables(self):
        from state_helpers import business_snapshot
        from job_agent.monitor.catchup import catchup
        from job_agent.service.read_tools import replies
        self.seed(); self.reply()
        before = business_snapshot(self.store.path)
        replies(); replies(unnotified=True); catchup(dry_run=True)
        self.assertEqual(business_snapshot(self.store.path), before)


    def test_category_filtered_reply_is_suppressed_without_resolving_credentials(self):
        from job_agent.service.read_tools import replies
        self.reply()
        (self.home/'config.yaml').write_text('notify:\n  enabled: true\n  channels:\n'
            '    hook: {type: webhook, enabled: true, url_env: UNSET_SYNTHETIC_HOOK}\n'
            'engine:\n  monitor:\n    platforms: [maimai]\n    notify: {reply: false}\n')
        with patch('job_agent.notify.secret', side_effect=AssertionError('no credentials')):
            self.assertEqual(replies()['items'][0]['monitor_tag'], 'suppressed')
            self.assertEqual(replies(unnotified=True)['items'], [])
        self.assertEqual(self.store.notifications(), [])

    def test_zhilian_fingerprint_proof_requires_actual_latest_reply_ingestion(self):
        from job_agent.monitor.repository import ingest
        from job_agent.platforms.base import ReplyEvent
        summary = self.seed('zhilian', cid='s', mid='summary:synthetic')
        cursor = ConversationCursor(self.store, 'zhilian', 168)
        cursor.acknowledge(summary)
        event = ReplyEvent('zhilian', 's:m', 'synthetic', '', '', 'incoming', 'hello',
                           summary.last_time, '', {'recruitment':True})
        self.assertEqual(ingest(self.store, 'zhilian', [event], cursor=cursor), 1)
        self.assertEqual(self.store.monitor_missing_conversations('zhilian', 168), {})
        self.store.connection.execute("DELETE FROM replies WHERE platform='zhilian'")
        self.assertEqual(set(self.store.monitor_missing_conversations('zhilian', 168)), {'s'})


class ReloadTests(unittest.TestCase):
    def test_daemon_reloads_platforms_and_policy_and_retains_last_good_on_invalid_yaml(self):
        from job_agent.browser.base import FakeBrowser
        from job_agent.monitor.runtime import run
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            path = Path(home)/'config.yaml'
            path.write_text('engine:\n  monitor: {platforms: [boss]}\n')
            ticks = []
            clock = itertools.count(0, 61)
            def poll(monitor, **kw):
                ticks.append((list(s.platform for s in monitor.sources), monitor.config.notify.enabled,
                              monitor.settings.allowed_hours, monitor.safety.config.notify.enabled))
                if len(ticks) == 1:
                    path.write_text('notify: {enabled: true}\nengine:\n  monitor: {platforms: [maimai], allowed_hours: ["01:00", "02:00"]}\n')
                if len(ticks) == 2:
                    monitor.browser.on_event('synthetic', 'recovered')
                    self.assertTrue(alert.call_args.args[0].enabled)
                    path.write_text('notify: {enabled: [PRIVATE BROKEN VALUE}\n')
                return dict(added=0, sent=0, failed=0, platforms={})
            with patch('job_agent.monitor.runtime.create_browser', return_value=FakeBrowser()), \
                 patch('job_agent.monitor.runtime.Monitor.poll_once', autospec=True, side_effect=poll), \
                 patch('job_agent.monitor.runtime.time.monotonic', side_effect=lambda: next(clock)), \
                 patch('job_agent.monitor.runtime.time.sleep'), \
                 patch('job_agent.browser.notifications.space_alert') as alert, \
                 self.assertLogs('job_agent.monitor.runtime', level='WARNING') as logs:
                self.assertEqual(run(should_stop=lambda: len(ticks) >= 3), 0)
            self.assertEqual(ticks[0], (['boss'], False, ('09:00','21:00'), False))
            self.assertEqual(ticks[1], (['maimai'], True, ('01:00','02:00'), True))
            self.assertEqual(ticks[2], ticks[1])
            self.assertNotIn('PRIVATE', str(logs.output))
