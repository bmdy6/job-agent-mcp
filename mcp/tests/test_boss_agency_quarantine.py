"""Durable no-contact quarantine, replacement selection, and conservative budgets."""
import json
import unittest
from unittest.mock import patch
from tests import test_daily as fixtures
from job_agent.engine.models import Job, Status, Reason


class AgencyQuarantineTest(unittest.TestCase):
    setUp=fixtures.DailyQueueTest.setUp
    job=fixtures.DailyQueueTest.job
    selected=fixtures.DailyQueueTest.selected

    def quarantine(self,jid):
        row=self.db.get_job(jid)
        job=Job(row['platform'],row['platform_job_id'],row['url'])
        # Production uses a confirmed batch; dry_run isolates this store-level fixture.
        self.db.dry_run=True
        self.db.add(job)
        self.db.update(job,Status.SKIPPED,Reason.AGENCY_IDENTITY_UNVERIFIED,error_detail='unverified agency')
        return job

    def test_persisted_quarantine_excludes_highest_candidate_and_refills_after_restart(self):
        high=self.job('agency',legacy_score=99)
        other=self.job('direct',legacy_score=50)
        job=self.quarantine(high)
        row=self.db.connection.execute('SELECT * FROM delivery_queue WHERE job_id=?',(high,)).fetchone()
        detail=json.loads(row['error_detail'])
        self.assertEqual(len(detail['agency_identity']['identity_digest']),64)
        self.assertFalse(self.db.daily_rebindable(row,job,{}))
        excluded={}
        self.assertEqual(self.selected(other,max_per_platform=1,planning_exclusions=excluded),[other])
        self.assertEqual(excluded['boss']['agency_identity_unverified'],1)
        from job_agent.store import SQLiteDeliveryStore
        with SQLiteDeliveryStore(self.db.path,dry_run=False) as reopened:
            self.assertEqual([r['id'] for r in reopened.daily_candidates(
                self.cfg.engine,cutoff=other,clock=self.now,max_per_platform=1)],[other])

    def test_identity_or_accepted_review_revision_allows_precheck_but_not_unknown_retry(self):
        high=self.job('agency',legacy_score=99)
        job=self.quarantine(high)
        self.assertEqual(self.selected(high),[])
        self.db.connection.execute("UPDATE jobs SET company='changed company' WHERE id=?",(high,))
        self.assertEqual(self.selected(high),[high])
        row=self.db.connection.execute('SELECT * FROM delivery_queue WHERE job_id=?',(high,)).fetchone()
        self.assertTrue(self.db.daily_rebindable(row,job,{}))
        # Restore identity; an explicit future contract-review revision permits recheck.
        self.db.connection.execute("UPDATE jobs SET company='甲' WHERE id=?",(high,))
        with patch('job_agent.platforms.boss.identity.AGENCY_IDENTITY_REVIEW_REVISION',2):
            self.assertEqual(self.selected(high),[high])
            self.db.record_delivery(high,status='unverified',reason_code='receipt_unknown')
            self.assertEqual(self.selected(high),[])
            self.assertFalse(self.db.daily_rebindable(row,job,{}))

    def test_quarantine_does_not_refund_real_attempts_or_ignore_existing_unknown(self):
        high=self.job('agency',legacy_score=99)
        other=self.job('direct',legacy_score=50)
        self.quarantine(high)
        self.db.connection.execute('INSERT INTO delivery_attempts VALUES(?,?)',(high,self.now))
        self.cfg.engine.platforms['boss'].daily_limit=1
        self.assertEqual(self.selected(other),[])
        self.assertEqual(len(self.db.attempt_times('boss')),1)
        self.cfg.engine.platforms['boss'].daily_limit=2
        self.assertEqual(self.selected(other),[other])

    def test_malformed_evidence_remains_quarantined_after_identity_change(self):
        high=self.job('agency')
        self.quarantine(high)
        self.db.connection.execute("UPDATE delivery_queue SET error_detail='unreadable' WHERE job_id=?",(high,))
        self.db.connection.execute("UPDATE jobs SET company='changed' WHERE id=?",(high,))
        self.assertEqual(self.selected(high),[])

    def test_no_contact_result_resolves_only_its_own_same_batch_marker(self):
        high=self.job('agency')
        row=self.db.get_job(high)
        job=Job('boss',row['platform_job_id'],row['url'])
        settings=self.cfg.engine.model_dump()
        token=self.db.create_batch([job],{'boss':'您好'},'',settings)
        self.db.confirm_batch(token,config=settings,daily=True)
        self.db.prepare_run(settings,batch_token=token)
        self.db.update(job,Status.UNVERIFIED,Reason.INTERRUPTED,self.now)
        self.db.update(job,Status.SKIPPED,Reason.AGENCY_IDENTITY_UNVERIFIED,error_detail='agency')
        self.assertTrue(self.db.not_started_proven(high))
        self.assertEqual(self.db.uncertain_events(),[])
        self.assertEqual(len(self.db.attempt_times('boss')),1)
        # A true unknown receipt must never be cleared by the new no-contact code.
        self.db.record_delivery(high,status='unverified',reason_code='receipt_unknown',batch_id=token)
        self.db.update(job,Status.SKIPPED,Reason.AGENCY_IDENTITY_UNVERIFIED,error_detail='agency')
        self.assertFalse(self.db.not_started_proven(high))
        self.assertEqual(len(self.db.uncertain_events()),1)

    def test_paused_platform_old_jobs_do_not_starve_new_runnable_platform(self):
        old=self.job('old-paused',platform='zhilian')
        new=self.job('new-direct')
        self.assertEqual(self.selected(old,blocked={'zhilian'}),[new])
        self.assertEqual(self.selected(old),[old,new])

    def test_zero_budget_old_platform_does_not_starve_other_platform_new_jobs(self):
        old=self.job('old-exhausted',platform='zhilian')
        new=self.job('new-direct')
        self.cfg.engine.platforms['zhilian'].daily_limit=0
        self.assertEqual(self.selected(old),[new])
        self.cfg.engine.platforms['zhilian'].daily_limit=1
        self.assertEqual(self.selected(old),[old,new])

    def test_same_daily_round_naturally_classifies_old_agency_then_replenishes_new_jobs(self):
        import os
        from job_agent.service.daily import daily_once
        self.cfg.daily.collect_enabled=True
        self.cfg.engine.platforms['boss'].daily_limit=4
        self.job('agency-old',legacy_score=99)
        self.job('paused-old',platform='zhilian')
        self.db.pause_platform('zhilian','risk_control')
        calls=[]
        def collect(**kw):
            self.job('direct-new',legacy_score=50)
            return {'platforms':{'boss':{'new':1}},'failed':0}
        def confirm(db,cfg,token,**kw):
            db.confirm_batch(token,config=cfg.engine.model_dump(),daily=True)
            db.prepare_run(cfg.engine.model_dump(),batch_token=token)
            for job in db.execution_jobs(token):
                calls.append(job.job_id)
                db.update(job,Status.UNVERIFIED,Reason.INTERRUPTED,self.now+len(calls))
                if job.job_id=='agency-old':
                    db.update(job,Status.SKIPPED,Reason.AGENCY_IDENTITY_UNVERIFIED,error_detail='agency')
                else:
                    db.update(job,Status.SENT,Reason.NONE)
            db.complete_batch(token)
        with patch.dict(os.environ,JOB_AGENT_HOME=self.tmp.name),patch('job_agent.service.daily.send',return_value=[]):
            result=daily_once(config=self.cfg,collect_fn=collect,confirm_fn=confirm)
        self.assertEqual(calls,['agency-old','direct-new'])
        self.assertEqual(result['delivery']['boss']['sent'],1)
        self.assertEqual(result['delivery']['boss']['reasons']['agency_identity_unverified'],1)
        self.assertEqual(len(self.db.attempt_times('boss')),2)

    def test_confirm_batch_daily_handles_agency_quarantined_row_without_index_error(self):
        high = self.job('agency-rebind', legacy_score=99)
        job = self.quarantine(high)
        settings = self.cfg.engine.model_dump()
        token = self.db.create_batch([job], {'boss': '您好'}, '', settings)
        with self.assertRaises(ValueError):
            self.db.confirm_batch(token, config=settings, daily=True)
        # Once the company identity changes, confirm_batch rebinds cleanly without IndexError.
        self.db.connection.execute("UPDATE jobs SET company='changed company' WHERE id=?", (high,))
        token2 = self.db.create_batch([job], {'boss': '您好'}, '', settings)
        self.db.confirm_batch(token2, config=settings, daily=True)
        self.assertEqual(self.db.get_batch(token2)['status'], 'confirmed')
