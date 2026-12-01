"""Synthetic append-only reporting regressions; no external providers."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from job_agent.store.database import Store
from job_agent.store.reporting import receipt_counts, success_counts
from job_agent.service.delivery_report import render
from job_agent.service.daily import receipt_context
from job_agent.config import Settings


class DailyReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name)/'synthetic.sqlite3', dry_run=True)
        self.addCleanup(self.store.connection.close)
        self.now = datetime(2026,12,1,22,tzinfo=ZoneInfo('Asia/Shanghai'))

    def job(self, platform, identity):
        return self.store.upsert_job(platform=platform, platform_job_id=identity)

    def event(self, job, status, reason='', stamp='2026-12-01T12:00:00Z', **kw):
        return self.store.record_delivery(job, status=status, reason_code=reason, created_at=stamp, **kw)

    def audit(self, job, target, code, stamp='2026-12-02T02:00:00Z'):
        return self.event(job,'sent','sent_confirmed',stamp,kind='reconcile',error_detail=json.dumps({
            'reconciliation':dict(job_id=job,latest_delivery_id=target,status='sent_confirmed',evidence=dict(code=code))}))

    def counts(self, **kw):
        return receipt_counts(self.store.connection,self.now,**kw)

    def test_mixed_native_effect_legacy_followup_manual_and_batch_scope(self):
        for i in range(13):
            job=self.job('zhilian',str(i))
            self.event(job,'unverified','interrupted')
            self.event(job,'sent' if i<9 else 'unverified', '' if i<9 else 'application_confirmed_greeting_unknown')
        for i in range(28):
            self.event(self.job('boss',str(i)),'sent')
        for kind in ('followup','legacy_snapshot','legacy_event','manual','import'):
            job=self.job('zhilian',kind)
            target=self.event(job,'sent',kind=kind)
            self.audit(job,target,'application_record')
        result=self.counts()
        self.assertEqual(result['zhilian']['application_confirmed'],13)
        self.assertEqual(result['zhilian']['complete_receipts'],9)
        self.assertEqual(result['zhilian']['partial'],4)
        self.assertEqual(result['boss']['greeting_confirmed'],28)
        self.assertEqual(result['boss']['application_confirmed'],0)
        self.assertEqual(result['boss']['attachment_confirmed'],0)
        self.assertEqual(self.counts(batch_ids=set()),{})
        # Compatibility field deliberately retains its existing wider sent semantics.
        self.assertGreater(success_counts(self.store.connection,self.now)['zhilian'],9)

    def test_reconcile_deduplicates_and_never_creates_new_day_or_complete_attachment(self):
        job=self.job('51job','partial')
        target=self.event(job,'unverified','application_confirmed_attachment_unknown')
        self.audit(job,target,'application_record')
        self.audit(job,target,'application_record_day')
        result=self.counts()['51job']
        self.assertEqual((result['application_confirmed'],result['complete_receipts'],result['attachment_confirmed']),(1,0,0))
        tomorrow=self.now.replace(day=2)
        self.assertEqual(receipt_counts(self.store.connection,tomorrow),{})
        imported=self.job('51job','external')
        self.audit(imported,999999,'application_record')
        self.assertEqual(self.counts()['51job']['application_confirmed'],1)

    def test_original_attempt_date_timezone_and_round_scope(self):
        self.store.connection.execute("INSERT INTO batches(token,jobs_json,greetings_json,attachment_name,config_hash,created_at) VALUES('round','[]','{}','','x','2026-12-01')")
        job=self.job('zhilian','midnight')
        self.event(job,'unverified','interrupted','2026-11-30T15:59:58Z',batch_id='round')
        attempted=datetime.fromisoformat('2026-11-30T15:59:59+00:00').timestamp()
        self.store.connection.execute('INSERT INTO delivery_attempts VALUES(?,?)',(job,attempted))
        target=self.event(job,'unverified','application_confirmed_greeting_unknown','2026-11-30T16:00:03Z',batch_id='round')
        self.audit(job,target,'zhilian_outgoing_message')
        self.assertEqual(self.counts(),{})
        yesterday=self.now.replace(month=11,day=30)
        counts=receipt_counts(self.store.connection,yesterday,batch_ids={'round'})['zhilian']
        self.assertEqual((counts['application_confirmed'],counts['complete_receipts'],counts['greeting_confirmed']),(1,1,1))
        self.assertEqual(receipt_counts(self.store.connection,yesterday,batch_ids={'other'}),{})

    def test_native_platform_receipts_and_render(self):
        for p in ('boss','51job','nowcoder'):
            self.event(self.job(p,'native'),'sent')
        z=self.job('zhilian','partial')
        self.event(z,'unverified','application_confirmed_greeting_unknown')
        unknown=self.job('zhilian','unknown')
        self.event(unknown,'unverified','effect_error')
        counts=self.counts()
        title,body=render({'boss':{'sent':1}},kind='每日投递',today_receipts=counts,
            round_receipts={},receipt_date='2026-12-01',receipt_timezone='Asia/Shanghai')
        self.assertNotIn('今日成功',title)
        self.assertIn('BOSS 招呼 1',title)
        self.assertIn('正式申请已确认 1，完整回执 0',body)
        self.assertIn('申请结果不明 1',body)
        self.assertIn('指定附件已确认 1',body)
        self.assertIn('本轮：无已记录动作',body)
        self.assertIn('2026-12-01 Asia/Shanghai',body)
        old_title,old_body=render({},kind='每日投递',today_success={'boss':99})
        self.assertIn('今日累计 未记录',old_title)
        self.assertIn('本轮：未记录',old_body)
        self.assertIn('BOSS 99',old_body)

    def test_pre_effect_skip_and_negative_audit_do_not_remain_unknown(self):
        job=self.job('zhilian','not-started')
        self.event(job,'unverified','interrupted')
        self.event(job,'skipped','not_started')
        self.assertEqual(self.counts(),{})
        self.event(self.job('zhilian','preflight-unknown'),'unverified','receipt_unknown')
        self.assertEqual(self.counts(),{})
        job=self.job('zhilian','negative')
        self.event(job,'unverified','interrupted')
        target=self.event(job,'unverified','effect_error')
        self.event(job,'failed','not_sent',kind='reconcile',error_detail=json.dumps({
            'reconciliation':dict(job_id=job,latest_delivery_id=target,status='not_sent',
                                  evidence=dict(code='explicit_not_applied'))}))
        self.assertEqual(self.counts()['zhilian']['uncertain'],0)
        self.assertEqual(self.counts()['zhilian']['application_confirmed'],0)

    def test_unverified_resume_flow_sent_is_not_a_formal_application(self):
        self.event(self.job('liepin','historical-native'),'sent')
        before = self.store.connection.total_changes
        self.store.connection.execute('PRAGMA query_only=ON')
        result = self.counts()['liepin']
        self.assertEqual(result['application_confirmed'],0)
        self.assertEqual(result['complete_receipts'],0)
        self.assertEqual(self.store.connection.total_changes,before)

    def test_repeated_native_success_does_not_move_an_existing_application(self):
        for token in ('yesterday','today'):
            self.store.connection.execute("INSERT INTO batches(token,jobs_json,greetings_json,attachment_name,config_hash,created_at) VALUES(?,'[]','{}','','x','2026-12-01')",(token,))
        job=self.job('zhilian','duplicate')
        self.event(job,'sent',stamp='2026-11-30T10:00:00Z',batch_id='yesterday')
        self.event(job,'sent',batch_id='today')
        self.assertEqual(self.counts(),{})
        self.assertEqual(self.counts(batch_ids={'today'}),{})

    def test_context_uses_configured_timezone_and_keeps_round_separate(self):
        from unittest.mock import patch
        self.event(self.job('boss','older-round'),'sent')
        with patch('job_agent.service.daily.datetime') as clock:
            clock.now.return_value=self.now
            context=receipt_context(self.store,Settings(engine={'timezone':'Asia/Shanghai'}),{'batches':{}})
        self.assertEqual(context['today_receipts']['boss']['greeting_confirmed'],1)
        self.assertEqual(context['round_receipts'],{})
        self.assertEqual(context['receipt_timezone'],'Asia/Shanghai')

    def test_projection_excludes_unrelated_history_and_private_columns(self):
        from job_agent.store.reporting import receipt_projection
        for i in range(150):
            self.event(self.job('boss',f'old-{i}'),'sent',stamp='2020-01-01T12:00:00Z')
        self.event(self.job('boss','current'),'sent')
        rows, attempts = receipt_projection(self.store.connection,self.now)
        self.assertEqual(len(rows),1)
        self.assertNotIn('greeting',rows[0].keys())
        self.assertEqual(self.counts()['boss']['greeting_confirmed'],1)

    def test_round_survives_midnight(self):
        self.store.connection.execute("INSERT INTO batches(token,jobs_json,greetings_json,attachment_name,config_hash,created_at) VALUES('round','[]','{}','','x','2026-12-01')")
        self.event(self.job('boss','midnight-round'),'sent',stamp='2026-11-30T15:59:59Z',batch_id='round')
        self.assertEqual(self.counts(),{})
        self.assertEqual(self.counts(batch_ids={'round'})['boss']['greeting_confirmed'],1)
