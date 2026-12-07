"""Reply eligibility uses immutable attempts, never success counters or queue state."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from job_agent.store import Store
from job_agent.store.delivery import SQLiteDeliveryStore
from job_agent.engine.models import Job
from job_agent.monitor.repository import sent_jobs


class EligibilityTests(unittest.TestCase):
    def test_history_matrix(self):
        cases = [
            ([('sent', '')], True),
            ([('unverified', 'interrupted')], True),
            ([('unverified', 'receipt_unknown')], False),
            ([('failed', 'precheck_error')], False),
            ([('failed', 'login_required')], False),
            ([('skipped', 'already_applied')], True),
            ([('unverified', 'application_confirmed_greeting_unknown')], True),
            ([('unverified', 'application_confirmed_attachment_unknown')], True),
            ([('unverified', 'interrupted'), ('skipped', 'not_started')], False),
        ]
        for platform in ('boss', 'zhilian', '51job', 'liepin', 'nowcoder', 'maimai'):
            for history, expected in cases:
                with self.subTest(platform=platform, history=history), tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), SQLiteDeliveryStore(home + "/jobs.sqlite3", dry_run=False) as store:
                    jid = store.upsert_job(platform=platform, platform_job_id='job')
                    batch = store.create_batch([Job(platform, 'job', 'https://example.com/job')], {platform: 'hello'}, '', {})
                    for status, reason in history:
                        store.record_delivery(jid, status=status, reason_code=reason, batch_id=batch)
                    self.assertEqual(jid in sent_jobs(store), expected)
                    store.record_delivery(jid, status='failed', reason_code='precheck_error', kind='attempt')
                    self.assertEqual(jid in sent_jobs(store), expected)

    def test_positive_facts_survive_later_attempts_and_reopen(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            with SQLiteDeliveryStore(home + "/jobs.sqlite3") as store:
                jid = store.upsert_job(platform='boss', platform_job_id='job')
                job = Job('boss', 'job', 'https://example.com/job')
                first, later, last = [store.create_batch([job], {'boss': 'hello'}, '', {}) for _ in range(3)]
                store.record_delivery(jid, status='unverified', reason_code='interrupted', batch_id=first)
                store.record_delivery(jid, status='unverified', reason_code='effect_error', batch_id=first)
                store.record_delivery(jid, status='unverified', reason_code='interrupted', batch_id=later)
                store.record_delivery(jid, status='skipped', reason_code='not_started', batch_id=later)
                store.record_delivery(jid, status='failed', reason_code='precheck_error', batch_id=last)
                store.pause_platform('boss')
                before = store.list_deliveries()
                self.assertIn(jid, sent_jobs(store))
                self.assertEqual(store.list_deliveries(), before)
                self.assertNotIn('sent', store.counts()['deliveries_by_status'])
            with Store(dry_run=True) as store:
                self.assertIn(jid, sent_jobs(store))
                self.assertEqual(store.paused_platforms(), {'boss': 'risk_control'})

    def test_legacy_unknown_without_batch_cannot_be_cancelled_by_other_attempt(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), Store() as store:
            jid = store.upsert_job(platform='boss', platform_job_id='job')
            store.record_delivery(jid, status='unverified', reason_code='interrupted')
            store.record_delivery(jid, status='skipped', reason_code='not_started')
            self.assertIn(jid, sent_jobs(store))

    def test_imported_interruption_without_attempt_provenance_is_ineligible(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), Store() as store:
            jid = store.upsert_job(platform='boss', platform_job_id='job')
            store.record_delivery(jid, status='unverified', reason_code='interrupted', kind='legacy_event')
            self.assertNotIn(jid, sent_jobs(store))

    def test_exact_negative_audit_cancels_only_its_provisional_attempt(self):
        cases = (
            ('readonly_retry', 'pending', 'readonly_not_applied', 'not_applied'),
            ('reconcile', 'failed', 'not_sent', 'not_sent'),
        )
        for kind, status, reason, outcome in cases:
            for earlier in (None, 'sent', 'unknown'):
                for linked in (True, False):
                    with self.subTest(kind=kind, earlier=earlier, linked=linked), tempfile.TemporaryDirectory() as home, \
                            patch.dict(os.environ, JOB_AGENT_HOME=home), SQLiteDeliveryStore(home + '/jobs.sqlite3') as store:
                        jid = store.upsert_job(platform='boss', platform_job_id='job')
                        job = Job('boss', 'job', 'https://example.invalid/job')
                        if earlier:
                            prior = store.create_batch([job], {'boss': 'hello'}, '', {})
                            store.record_delivery(jid, status='sent' if earlier == 'sent' else 'unverified',
                                                  reason_code='' if earlier == 'sent' else 'interrupted', batch_id=prior)
                        batch = store.create_batch([job], {'boss': 'hello'}, '', {})
                        store.record_delivery(jid, status='unverified', reason_code='interrupted', batch_id=batch)
                        target = store.record_delivery(jid, status='unverified', reason_code='receipt_unknown', batch_id=batch)
                        evidence = {'job_id': jid, 'status': outcome, 'latest_delivery_id': target if linked else -1}
                        detail = {'reconciliation': evidence} if kind == 'reconcile' else evidence
                        store.record_delivery(jid, status=status, reason_code=reason, kind=kind,
                                              error_detail=json.dumps(detail))
                        before = store.list_deliveries()
                        self.assertEqual(jid in sent_jobs(store), bool(earlier) or not linked)
                        self.assertEqual(store.list_deliveries(), before)


class SourceLoopTests(unittest.TestCase):
    def source_page(self, platform):
        import time
        from job_agent.browser.base import FakePage
        from job_agent.platforms.registry import REPLY_SOURCES
        stamp = time.time() * 1000
        body = '方便发一份简历吗？'
        if platform == 'boss':
            from test_boss_monitor import MonitorSourceTests
            page = MonitorSourceTests().page(
                [dict(encryptJobId='job', uniqueId='session', lastMsgId='m', unreadCount=1, lastTS=stamp)],
                dict(current_job_id='job', current_conversation_id='session', rows=[dict(
                    id='m', job_id='job', conversation_id='session', direction='incoming', body=body, time=stamp/1000)]))
        elif platform == 'zhilian':
            page = FakePage('p2', {'zhilian.state': {}, 'zhilian.list': {'rows': [dict(
                sessionId='s', jobNumber='job', sendTime=stamp, text=body, unreadCount=1)]},
                'zhilian.select_session': True, 'zhilian.messages': {'messages': [dict(
                    session=dict(sessionId='s', jobNumber='job'),
                    msg=dict(idServer='m', time=stamp, type='text', fromMe=False, flow='in', body=body))]}})
        elif platform == 'liepin':
            page = FakePage('p2', {'liepin.guard': {}, 'liepin.contacts': [dict(
                id='c', index=0, lastMsgId='m', lastTime=stamp, unreadCount=1)],
                'liepin.select_contact': True, 'liepin.messages': dict(ready=True, contact={'id': 'c'}, items=[dict(
                    msgId='m', msg=body, msgTime=stamp, direction='1', msgType='txt', extType=1,
                    bizData={'communicateJobId': 'job'})])})
        elif platform == 'nowcoder':
            page = FakePage('p2', {'nowcoder.guard': {'logged_in': True},
                'nowcoder.roster': dict(status=200, code=0, data=dict(datas=[dict(
                    id=1, jobId=2, hrId=3, jobName='Role', latestMsg=dict(id=4, createTime=stamp),
                    unreadCount=1)], totalCount=1, totalPage=1)),
                'nowcoder.messages': dict(status=200, code=0, owner_id=5, conversation_id='1',
                    data={'messageList': [dict(id=4, sender=3, createTime=stamp, content=body)]})})
        else:
            from urllib.parse import urlsplit, parse_qs
            from test_job51_status import snapshot
            class FilterPage(FakePage):
                def evaluate(self, js):
                    tag = parse_qs(urlsplit(self._url).query).get('tagType', [''])[0]
                    return snapshot(tag)  # Same synthetic application in all filters.
            page = FilterPage('p2')
        return REPLY_SOURCES[platform](), page

    def test_real_sources_unknown_reply_classification_and_restart(self):
        from job_agent.browser.base import FakeBrowser, FakeSpace
        from job_agent.config import Settings
        from job_agent.monitor import Monitor
        histories = [
            ([('sent', '')], True),
            ([('unverified', 'interrupted'), ('unverified', 'receipt_unknown')], True),
            ([('unverified', 'interrupted')], True),
            ([('unverified', 'application_confirmed_greeting_unknown')], True),
            ([('unverified', 'application_confirmed_attachment_unknown')], True),
            ([('failed', 'precheck_error')], False),
            ([('unverified', 'receipt_unknown')], False),
            ([('unverified', 'interrupted'), ('skipped', 'not_started')], False),
        ]
        for platform in ('boss', 'zhilian', '51job', 'liepin', 'nowcoder'):
            for history, eligible in histories:
                with self.subTest(platform=platform, history=history), tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home), patch('job_agent.notify.send_one') as send, patch('job_agent.service.reply_classification.request_completion', side_effect=AssertionError('No paid API')):
                    cfg = Settings.model_validate({'notify': {'enabled': False}, 'engine': {'monitor': {'platforms': [platform]}}})
                    ident = {'51job': '900001', 'nowcoder': '2'}.get(platform, 'job')
                    with SQLiteDeliveryStore(home + '/jobs.sqlite3', dry_run=False) as store:
                        jid = store.upsert_job(platform=platform, platform_job_id=ident)
                        batch = store.create_batch([Job(platform, ident, 'https://example.com/job')], {platform: 'hello'}, '', {})
                        for status, reason in history:
                            store.record_delivery(jid, status=status, reason_code=reason, batch_id=batch)
                        store.save_monitor_conversations(platform, 1, [])
                        before = store.list_deliveries()
                    for cycle in range(2):
                        with Store() as store:
                            source, page = self.source_page(platform)
                            space = FakeSpace(cfg.engine.monitor.task_space_name, pages=[page])
                            result = Monitor(FakeBrowser({space.name: space}), [source], store, cfg).poll_once()
                            self.assertEqual(result['failed'], 0, result)
                            replies = store.list_replies()
                            # Verified HR chat is independently listenable, even
                            # without a positive application receipt. Status-only
                            # feeds and adapters without this evidence stay gated.
                            listenable = eligible or platform in {'boss','zhilian','nowcoder'}
                            self.assertEqual(result['added'] > 0, listenable and cycle == 0)
                            self.assertEqual(bool(replies), listenable)
                            if listenable:
                                self.assertEqual(replies[0]['id_origin'], 'application_status' if platform == '51job' else 'platform')
                                self.assertEqual(replies[0]['classification_source'], 'excluded' if platform == '51job' else 'rule')
                                if platform != '51job':
                                    self.assertEqual(replies[0]['classification'], 'resume_request')
                            self.assertEqual(store.list_deliveries(), before)
                            self.assertEqual(store.paused_platforms(), {})
                            self.assertTrue(page.closed)
                            self.assertFalse(any(a[0] in {'fill', 'press'} for a in page.actions))
                    send.assert_not_called()
