"""Official verification is risk control, not an ordinary login recovery."""
import json
import subprocess
import unittest
from job_agent.browser.base import FakeBrowser, FakePage, FakeSpace
from job_agent.engine.models import Job
from job_agent.platforms.boss import pages
from job_agent.platforms.boss.apply import BossAdapter


class BossSecurityProjection(unittest.TestCase):
    def project(self,path,login_visible=False):
        setup='''
const location={pathname:PATH};
const getComputedStyle=()=>({visibility:'visible'});
const document={title:'',body:{innerText:''},querySelectorAll(selector){
 return LOGIN_VISIBLE && selector==='.login-dialog, .sign-form, input[type=password]'
  ? [{getClientRects:()=>[{}]}] : [];
}};
'''.replace('PATH',json.dumps(path)).replace('LOGIN_VISIBLE',json.dumps(login_visible))
        return json.loads(subprocess.check_output(
            ['node','-e',setup+'console.log(JSON.stringify(('+pages.STATE_JS+')()));'],
            text=True,timeout=5))

    def test_official_verify_is_risk_and_ordinary_login_stays_login(self):
        for path,visible,risk,login in (
            ('/web/passport/zp/verify.html',False,True,False),
            ('/web/passport/zp/verify.html',True,True,False),
            ('/web/passport/login',False,False,True),
            ('/job_detail/fixture.html',True,False,True),
            ('/job_detail/fixture.html',False,False,False)):
            with self.subTest(path=path,visible=visible):
                out=self.project(path,visible)
                self.assertEqual((out['risk'],out['login_required']),(risk,login))
                if risk:
                    with self.assertRaises(pages.RiskControl):pages.guard(out)
                elif login:
                    with self.assertRaises(pages.LoginRequired):pages.guard(out)
                else:pages.guard(out)

    def test_security_and_login_both_stop_before_any_click(self):
        for path,error in (
            ('/web/passport/zp/verify.html',pages.RiskControl),
            ('/web/passport/login',pages.LoginRequired)):
            with self.subTest(path=path):
                page=FakePage('p1',{'boss.state':self.project(path)})
                adapter=BossAdapter(FakeBrowser({'test':FakeSpace('test',pages=[page])}),{})
                with self.assertRaises(error):
                    adapter.open_job(Job('boss','fixture','https://www.zhipin.com/job_detail/fixture.html'),'test')
                self.assertTrue(page.closed)
                self.assertFalse(adapter.attempted)
                self.assertFalse(any(a[0] in {'click','fill','press'} for a in page.actions))
