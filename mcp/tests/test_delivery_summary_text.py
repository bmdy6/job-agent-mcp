import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from job_agent.engine.models import Job, Record, Status, Reason
from job_agent.service.deliver import summary, DETAIL_MARK


class DeliverySummaryTest(unittest.TestCase):
    def test_lists_platform_company_title_result_and_link(self):
        ok = Record(Job('boss', 'j1', 'https://www.zhipin.com/job_detail/j1.html'), Status.SENT)
        bad = Record(Job('boss', 'j2', 'https://www.zhipin.com/job_detail/j2.html'), Status.UNVERIFIED, Reason.EFFECT_ERROR)
        text = summary([ok, bad], dry_run=False, details={('boss', 'j1'): dict(company='甲公司', title='Agent 开发', salary='10-15K', city='合肥')})
        self.assertRegex(text, r'BOSS +1 +1 +0 +0 ')
        self.assertIn('✅ 甲公司｜Agent 开发｜10-15K｜合肥 — 成功', text)
        self.assertNotIn('https://', text)
        self.assertIn('⚠️ 未提供｜未提供｜未提供｜未提供 — 不明：执行中出错，结果未知', text)
        self.assertRegex(text, r'BOSS +1 ')
        self.assertIn(DETAIL_MARK, text)

    def test_manual_deferred_batch_does_not_promise_automatic_resumption(self):
        from job_agent.config import Settings
        from unittest.mock import patch
        pending=Record(Job('51job','busy','https://jobs.51job.com/all/123.html'),Status.PENDING,Reason.PLATFORM_BUSY)
        with patch('job_agent.service.delivery_report.next_resume',return_value='2099-11-29T15:00:00+08:00') as resume:
            text=summary([pending],dry_run=False,config=Settings())
        self.assertNotIn('自动继续',text)
        resume.assert_not_called()
        with patch('job_agent.service.delivery_report.next_resume',return_value=None) as resume:
            summary([pending],dry_run=False,config=Settings(),auto_resume=True)
        resume.assert_called_once()

    def test_durable_notification_renderer_preserves_the_run_mode(self):
        from job_agent.config import Settings
        from job_agent.service.deliver import configure_summary_notifications
        from unittest.mock import Mock, patch
        for automatic in [False,True]:
            store=Mock();store.execution_jobs.return_value=[];store.records.return_value=[]
            configure_summary_notifications(store,Settings(),auto_resume=automatic)
            render=store.configure_notifications.call_args.args[1]
            with patch('job_agent.service.delivery_report.today_success_counts',return_value={}), \
                 patch('job_agent.store.reporting.hourly_times',return_value={}), \
                 patch('job_agent.service.deliver.summary',return_value='title\n\nbody') as summary_call:
                self.assertEqual(render('batch'),('title','body'))
            self.assertEqual(summary_call.call_args.kwargs['auto_resume'],automatic)


if __name__ == '__main__':
    unittest.main()
