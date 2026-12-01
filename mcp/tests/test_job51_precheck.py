"""Offline reproduction of a 51job WAF page with no application control."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from job_agent.engine.adapters import FakeAdapter

from job_agent.browser.base import FakeBrowser, FakePage, FakeSpace, PageTimeout
from job_agent.config.engine import EngineSettings
from job_agent.engine.models import Job, Reason, Status
from job_agent.engine.preflight import FakePreflight
from job_agent.engine.queue import DeliveryEngine
from job_agent.engine.spaces import FakeTaskSpaces
from job_agent.platforms.availability import JobUnavailable
from job_agent.platforms.job51 import pages
from job_agent.platforms.job51.apply import Job51Adapter
from job_agent.store import SQLiteDeliveryStore


class WafPage(FakePage):
    def __init__(self, *, text='为了更好的访问体验，请进行验证', visible=True, button=False, challenge_text=''):
        super().__init__('p2')
        self.text, self.visible, self.button = text, visible, button
        self.challenge_text = challenge_text

    def evaluate(self, js):
        self.actions.append(('evaluate', js[:80]))
        script = r'''
const challenge={innerText:CHALLENGE_TEXT,getClientRects:()=>VISIBLE?[{}]:[]};
const button={getClientRects:()=>[{}]};
globalThis.location={pathname:'/all/example.html'};
globalThis.document={body:{innerText:TEXT},querySelector:()=>null,querySelectorAll:selector=>
 selector.includes('.nc-container')?[challenge]:selector==='.apply-btn-new.big'&&BUTTON?[button]:[]};
globalThis.getComputedStyle=()=>({visibility:'visible'});
let tick=0;Date.now=()=>tick++*11000;
console.log(JSON.stringify(await (SCRIPT)()));
'''
        for key, value in [('CHALLENGE_TEXT', json.dumps(self.challenge_text)), ('TEXT', json.dumps(self.text)), ('VISIBLE', json.dumps(self.visible)),
                           ('BUTTON', json.dumps(self.button)), ('SCRIPT', js)]:
            script = script.replace(key, value)
        return json.loads(subprocess.check_output(['node', '--input-type=module'], input=script, text=True, timeout=5))


def setup(page):
    return Job51Adapter(FakeBrowser({'test': FakeSpace('test', pages=[page])}),
                        SimpleNamespace(greeting_max_length=800))


JOB = Job('51job', 'example', 'https://jobs.51job.com/all/example.html')


class Job51PrecheckTests(unittest.TestCase):
    def test_visible_waf_is_risk_before_waiting_for_missing_apply(self):
        page = WafPage()
        adapter = setup(page)
        with self.assertRaises(pages.RiskControl):
            adapter.open_job(JOB, 'test')
        self.assertFalse(adapter._attempted)
        self.assertFalse(any(a[0] in {'click', 'fill', 'press'} for a in page.actions))
        adapter.close()
        self.assertTrue(page.closed)

    def test_existing_visible_verification_text_is_still_risk(self):
        with self.assertRaises(pages.RiskControl):
            setup(WafPage(text='普通页面文字', challenge_text='验证码')).open_job(JOB, 'test')

    def test_hidden_challenge_and_unrelated_body_text_do_not_pause(self):
        for text, visible in [('为了更好的访问体验，请进行验证', False), ('普通页面文字', True)]:
            with self.subTest(text=text, visible=visible):
                page = WafPage(text=text, visible=visible, button=True)
                adapter = setup(page)
                adapter.open_job(JOB, 'test')
                adapter.close()

    def test_missing_button_without_waf_remains_timeout(self):
        with self.assertRaises(PageTimeout):
            setup(WafPage(visible=False)).open_job(JOB, 'test')

    def test_explicit_closed_job_still_skips_without_apply(self):
        with self.assertRaises(JobUnavailable):
            setup(WafPage(text='职位已关闭', visible=False)).open_job(JOB, 'test')

    def test_job_state_detects_waf_after_readiness(self):
        page = WafPage()
        with self.assertRaises(pages.RiskControl):
            pages.applied(page.evaluate(pages.JOB_JS), JOB.job_id)

    def test_engine_persists_risk_and_leaves_next_job_pending(self):
        page = WafPage()
        adapter = setup(page)
        cfg = EngineSettings(platforms={'51job': dict(enabled=True, greeting='',
                             greeting_max_length=800, interval_seconds=0)})
        with tempfile.TemporaryDirectory() as tmp:
            with SQLiteDeliveryStore(Path(tmp)/'queue.sqlite3') as store:
                fake = FakeAdapter()
                engine = DeliveryEngine(store, cfg, {'51job': fake}, FakePreflight(), FakeTaskSpaces())
                engine.enqueue([JOB, Job('51job', 'next', 'https://jobs.51job.com/all/next.html')])
                with patch.object(fake, 'open_job', side_effect=lambda *args: adapter.open_job(JOB, 'test')), \
                     patch.object(fake, 'close', side_effect=adapter.close):
                    engine.run()
                records = store.records()
                self.assertEqual((records[0].status, records[0].reason), (Status.FAILED, Reason.RISK_CONTROL))
                self.assertEqual(records[1].status, Status.PENDING)
                self.assertTrue(page.closed)
                self.assertIn('51job', store.paused_platforms())
                self.assertNotIn('send_greeting', fake.calls)
                self.assertFalse(any(a[0] in {'click', 'fill', 'press'} for a in page.actions))
