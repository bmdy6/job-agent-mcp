import json
import subprocess
import unittest
from job_agent.browser.base import FakePage, FakeSpace
from job_agent.platforms.availability import JobUnavailable
from job_agent.platforms.base import JobListing
from job_agent.platforms.maimai import pages
from job_agent.platforms.maimai.search import MaimaiJobSource


class MaimaiUnavailableTests(unittest.TestCase):
    def test_observed_404_is_projected_as_unavailable(self):
        script='''global.document={body:{innerText:'404\\n服务器正在紧急搜索它的人脉 ...'},querySelectorAll:()=>[]};
global.location={href:'https://maimai.cn/n/job/geo/missing'};
console.log(JSON.stringify((%s)()));''' % pages.GUARD_JS
        d=json.loads(subprocess.check_output(['node','-e',script],text=True,timeout=5))
        self.assertTrue(d['unavailable'])
        with self.assertRaises(JobUnavailable):pages.guard(d)

    def test_removed_job_refuses_before_waiting_for_a_nonexistent_heading(self):
        p=FakePage('p2',{'maimai.guard':{'url':'https://maimai.cn/n/job/geo/missing','unavailable':True}})
        space=FakeSpace('test',pages=[p]);job=JobListing('maimai','missing','https://maimai.cn/n/job/geo/missing','Example','AI developer')
        with self.assertRaises(JobUnavailable):MaimaiJobSource().detail(space,job)
        self.assertFalse(any(a[0]=='wait_for' for a in p.actions))
        self.assertTrue(p.closed)
