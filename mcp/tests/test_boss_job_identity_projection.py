"""Observed public detail layout; agency/client identity remains unsupported."""
import json
import subprocess
import unittest
from job_agent.platforms.boss.pages import JOB_IDENTITY_JS


class JobIdentityProjection(unittest.TestCase):
    def test_agency_markers_and_direct_company_projection(self):
        for marker in ('猎头职位', '代招职位', ''):
            with self.subTest(marker=marker):
                setup = '''
const marker=MARKER;
const document={
 querySelector(selector){
   if(selector==='.job-banner h1')return {innerText:' AI工程师 '};
   return marker && selector.includes('[alt="'+marker+'"]') ? {} : null;
 },
 querySelectorAll(selector){
   if(selector!=='.company-info a')throw new Error('unexpected selector');
   return marker ? [] : [{innerText:' 直招公司 '}];
 }
};
'''.replace('MARKER', json.dumps(marker))
                out=json.loads(subprocess.check_output(
                    ['node','-e',setup+'console.log(JSON.stringify(('+JOB_IDENTITY_JS+')()));'],
                    text=True,timeout=5))
                self.assertEqual(out['title'],'AI工程师')
                self.assertEqual(out['agency'],bool(marker))
                if marker:
                    self.assertNotIn('company',out)
                else:
                    self.assertEqual(out['company'],'直招公司')
