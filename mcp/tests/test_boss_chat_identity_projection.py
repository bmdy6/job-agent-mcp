"""Offline regression for the 2026-12-04 chat source without jobName."""
import json
import subprocess
import unittest

from job_agent.platforms.boss import pages


class ChatIdentityProjection(unittest.TestCase):
    def project(self, job_name=None, header=' AI工程师 ', pinned=False):
        source = dict(encryptJobId='job', uniqueId='session', brandName='Company', title='招聘经理')
        if job_name is not None:
            source['jobName'] = job_name
        setup = '''
const source=SOURCE, pinned=PINNED, header=HEADER;
const node={__vue__:{$props:{source}}};
const selected={closest:()=>pinned?null:node};
const owner={__vue__:{$parent:{$parent:{topList:[source]}}}};
const message={getAttribute:()=> 'mid', classList:{contains:c=>c==='item-friend'},
 querySelector:s=>s==='.text-content'?{textContent:'你好'}:null};
const document={
 querySelector:s=>s==='.friend-content.selected'?selected:s==='[role=listitem]'?owner:
   s==='.position-name'&&header!==null?{innerText:header}:null,
 querySelectorAll:s=>s==='.friend-top'?[selected]:s==='.message-item[data-mid]'?[message]:[]
};
'''.replace('SOURCE', json.dumps(source)).replace('PINNED', json.dumps(pinned)).replace('HEADER', json.dumps(header))
        script = setup + '\nconsole.log(JSON.stringify({identity:(' + pages.CHAT_IDENTITY_JS + ')(),messages:(' + pages.MESSAGES_JS + ')()}));'
        return json.loads(subprocess.check_output(['node', '-e', script], text=True, timeout=5))

    def test_missing_job_name_uses_header_for_identity_and_replies(self):
        for pinned in (False, True):
            with self.subTest(pinned=pinned):
                data = self.project(pinned=pinned)
                identity = data['identity']
                self.assertEqual(identity, dict(job_id='job', conversation_id='session', company='Company',
                                                title='AI工程师', header_title='AI工程师'))
                self.assertTrue(pages.matching_chat(dict(company='Company', title='AI工程师'), identity, 'job'))
                self.assertEqual(data['messages']['rows'][0]['job_title'], 'AI工程师')

    def test_source_job_name_still_requires_matching_header(self):
        data = self.project(job_name='旧岗位')
        self.assertEqual(data['identity']['title'], '旧岗位')
        self.assertEqual(data['messages']['rows'][0]['job_title'], '旧岗位')
        self.assertFalse(pages.matching_chat(dict(company='Company', title='AI工程师'), data['identity'], 'job'))

    def test_missing_header_never_uses_hr_role_for_chat_identity(self):
        data = self.project(header=None)
        self.assertFalse(pages.matching_chat(dict(company='Company', title='招聘经理'), data['identity'], 'job'))
        self.assertEqual(data['messages']['rows'][0]['job_title'], '招聘经理')

    def test_matching_chat_remains_strict_when_title_is_absent(self):
        current = dict(job_id='job', company='Company', header_title='AI工程师')
        self.assertFalse(pages.matching_chat(dict(company='Company', title='AI工程师'), current, 'job'))
