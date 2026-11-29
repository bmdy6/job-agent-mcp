"""Original-site applied marker has no data-selector; chat alone is insufficient."""
import json
import subprocess
import unittest
from job_agent.platforms.liepin import pages


class LiepinApplyProjectionTests(unittest.TestCase):
    def project(self, controls):
        script = '''const controls = %s;
const nodes = controls.map(c => ({innerText:c.text,
 getAttribute:k=>(c.attributes||{})[k]??null,
 getClientRects:()=>c.hidden?[]:[{}]}));
global.document={querySelectorAll:selector=>nodes.filter(n=>
 !selector.includes('[data-selector]') || n.getAttribute('data-selector'))};
console.log(JSON.stringify((%s)()));
''' % (json.dumps(controls), pages.JOB_JS)
        return json.loads(subprocess.check_output(['node','-e',script],text=True,timeout=5))

    def test_visible_applied_anchor_without_data_selector_is_positive(self):
        data = self.project([
            {'text':'已投递','attributes':{'class':'btn-minor disabled'}},
            {'text':'继续聊','attributes':{'data-selector':'chat-chat','data-jobid':'90000001'}}])
        self.assertIs(pages.applied(data), True)

    def test_hidden_applied_marker_cannot_override_unapplied_controls(self):
        data = self.project([
            {'text':'已投递','hidden':True,'attributes':{'class':'btn-minor disabled'}},
            {'text':'投简历','attributes':{'data-selector':'apply-job'}},
            {'text':'聊一聊','attributes':{'data-selector':'chat-chat'}}])
        self.assertIs(pages.applied(data), False)

    def test_chat_only_remains_unknown_and_conflicting_visible_markers_refuse(self):
        for controls in [
            [{'text':'继续聊','attributes':{'data-selector':'chat-chat'}}],
            [{'text':'已投递'}, {'text':'投简历','attributes':{'data-selector':'apply-job'}}]
        ]:
            with self.subTest(controls=controls), self.assertRaises(pages.Unverified):
                pages.applied(self.project(controls))
