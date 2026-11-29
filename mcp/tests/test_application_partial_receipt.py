import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import test_engine
from job_agent.engine.models import Status
from job_agent.platforms.job51 import pages
from job_agent.service.deliver import summary


class PartialReceiptTests(unittest.TestCase):
    setUp=test_engine.EngineTest.setUp
    make_engine=test_engine.EngineTest.make_engine
    jobs=test_engine.EngineTest.jobs

    def test_verified_application_without_file_has_a_distinct_no_retry_reason(self):
        self.engine.enqueue(self.jobs(1))
        error=pages.AttachmentUnverified('我的申请已确认、附件未确认')
        error.code='application_confirmed_attachment_unknown'
        with patch.object(self.adapter,'send_greeting',side_effect=error) as send:
            self.engine.run();self.engine.run()
        send.assert_called_once()
        row=self.store.records()[0]
        self.assertEqual(row.status,Status.UNVERIFIED)
        self.assertEqual(row.reason.value,'application_confirmed_attachment_unknown')
        text=summary([row],dry_run=False)
        self.assertIn('待核验',text.splitlines()[0])
        self.assertIn('申请已确认',text)
        self.assertIn('附件未确认',text)

    def test_resume_status_retains_application_only_without_attachment_success(self):
        from job_agent.store import Store
        from job_agent.service.resume_status import resume_status
        with tempfile.TemporaryDirectory() as home:
            path=Path(home)/'jobs.sqlite3'
            with Store(path) as store:
                jid=store.upsert_job(platform='51job',platform_job_id='one',company='Example',title='Developer',url='https://jobs.51job.com/all/1.html')
                store.record_delivery(jid,status='unverified',kind='attempt',reason_code='application_confirmed_attachment_unknown',attachment_name='requested')
            result=resume_status(database=path,include_jobs=True)
        self.assertEqual(result['items'][0]['receipt_status'],'application_only')
        self.assertEqual(result['platforms']['51job']['counts']['attachment_receipt_confirmed'],0)
