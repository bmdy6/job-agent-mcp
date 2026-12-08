"""Compare the complete public projection with the actual pre-v7 code."""
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
BASE='0e89441'


# Public snapshots have independent history and omit private migration baselines.
HAS_BASE = bool(shutil.which('git')) and subprocess.run(
    ['git', '-C', str(ROOT), 'cat-file', '-e', BASE + '^{commit}'],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

@unittest.skipUnless(HAS_BASE, 'Private historical baseline is unavailable in public snapshots or shallow clones')

class StateProjectionTest(unittest.TestCase):
    def test_v6_v7_public_outputs_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);base=root/'base';base.mkdir();home=root/'home';home.mkdir()
            # Export the real v6 code, without touching another agent's checkout.
            import io,tarfile
            archive=subprocess.check_output(['git','-C',str(ROOT),'archive',BASE])
            with tarfile.open(fileobj=io.BytesIO(archive)) as stream:
                stream.extractall(base,filter='data')
            oldenv={**os.environ,'JOB_AGENT_HOME':str(home),'PYTHONPATH':str(base/'mcp')}
            seed='''from job_agent.store import Store
from pathlib import Path
from job_agent.config import job_agent_home
import json
h=job_agent_home()
(h/'config.yaml').write_text('engine:\\n  platforms:\\n    boss: {enabled: true, greeting_max_length: 1000}\\n')
with Store() as s:
 j=s.upsert_job(platform='boss',platform_job_id='synthetic',company='Synthetic company',title='Synthetic job')
 s.record_delivery(j,status='sent',greeting='synthetic',created_at='2026-11-27T00:00:00+00:00')
 s.add_reply(j,message_id='synthetic',direction='inbound',body='synthetic',occurred_at='2026-11-28T00:00:00+00:00')
diag={'boss':{'count':0,'stage':'complete','reason_code':'ok','last_success_at':1795867000}}
for name,data in {'monitor-state.json':diag,'monitor-runtime.json':dict(state='running',started_at=1795866000,last_success_at=1795867000,last_poll_at=1795867000,platforms=diag,result={'failed':0,'platforms':{'boss':{'status':'ok'}}}),'heartbeat-state.json':{},'monitor-policy.json':{'cutoff':0,'activated_at':1,'backfill_hours':24}}.items():
 (h/name).write_text(json.dumps(data))
(h/'own-tasks').mkdir()
(h/'own-tasks'/'delivery.json').write_text(json.dumps({'id':'synthetic','status':'completed','pid':123}))
'''
            subprocess.run([sys.executable,'-c',seed],cwd=base,env=oldenv,check=True,capture_output=True)
            probe=(Path(__file__).with_name('state_projection_probe.py')).read_text()
            before=json.loads(subprocess.check_output([sys.executable,'-c',probe],cwd=base,env=oldenv))
            newenv={**oldenv,'PYTHONPATH':str(ROOT/'mcp')}
            subprocess.run([sys.executable,'-c','from job_agent.store import Store; Store(migrate=True).close()'],cwd=ROOT,env=newenv,check=True,capture_output=True)
            after=json.loads(subprocess.check_output([sys.executable,'-c',probe],cwd=ROOT,env=newenv))
            # Compare the same configuration contract. Greeting defaults were
            # added after this fixed v6 baseline. Normalize only config via
            # today's validated parser; all runtime/business projections stay exact.
            from job_agent.config import Settings
            for projection in (before,after):
                # The seed never configured Zhilian. Its implicit default now
                # explicitly retains platform_default; ignore the old parser's
                # generic send_message value when comparing configuration.
                projection['status']['job_agent']['engine']['platforms']['zhilian'].pop('greeting_mode', None)
                # This seed also leaves company normalization at its implicit
                # default. Expanded legal/industry suffixes are an intentional
                # policy change; compare both projections with today's defaults.
                projection['status']['job_agent']['engine']['cooldown'].pop('company_patterns', None)
                projection['status']['job_agent'] = Settings.model_validate(projection['status']['job_agent']).model_dump(mode='json')
            # Accounting fields were added and the default monitor label was
            # neutralized. Compare unchanged business projections exactly.
            self.assertEqual(before['status']['monitor']['service'],'com.bmdy6.job-agent-monitor')
            self.assertEqual(after['status']['monitor']['service'],'com.job-agent.monitor')
            before['status']['monitor']['service']=after['status']['monitor']['service']
            for section in ('funnel_stats','dashboard'):
                self.assertIn('llm_usage',after[section])
                after[section].pop('llm_usage')
            self.assertIn('llm_usage',after['dashboard']['funnel'])
            after['dashboard']['funnel'].pop('llm_usage')
            import re
            after['dashboard_html']=re.sub(r'<section><h2>模型调用与费用</h2>.*?</section>','',after['dashboard_html'])
            # The cohort note dropped an internal ticket number; the meaning is unchanged.
            before=json.loads(json.dumps(before,ensure_ascii=False).replace('（复用 #'+'59）','（与招呼语版本哈希相同）'))
            # The new diagnostic contract makes provenance and unchecked state explicit.
            old_monitor = before['status']['monitor']
            queried = old_monitor['deployment']
            old_monitor['client_deployment'] = {'executing_commit': queried['executing_commit']}
            old_monitor['installation_deployment'] = {k: queried[k] for k in ('commit','schema_version','runtime')}
            old_monitor['deployment'] = dict.fromkeys(('commit','executing_commit','schema_version','runtime'))
            old_monitor['deployment']['verified'] = False
            checks = before['setup_check']
            checks['collection_budget'] = {'ok':True,'required':False,'warnings':[]}
            checks['daily_last_run'].update(ok=False,required=False,status='not_checked',verified=False)
            checks['ego'].update(executable=sys.executable,required=True)
            checks['ego_spaces'].update(required=False,status='not_checked',
                reason='本检查不验证投递/监听空间所有权，需相应引擎预检确认；登录预检使用采集空间')
            checks['monitor_diagnostics'].update(required=False,status='passed',verified=True,deployment=None)
            checks['platform_limits']['required'] = False
            checks['platform_sessions'].update(ok=False,required=True,status='not_checked',verified=False)
            checks['platform_sessions']['platforms']['boss'] = dict(platform='boss',ok=False,required=True,status='not_checked',verified=False,reason='live_probe_required')
            # Dashboard additions are intentional; retain exact old data comparison
            # and compare the stable metric contract across the new HTML layout.
            for key in ('ops', 'roles', 'selection', 'reply_details', 'tailor_runs'):
                self.assertIn(key, after['dashboard'])
                after['dashboard'].pop(key)
            # Length-based A/B data is additive. Keep comparing every existing
            # cohort count, rate, confidence interval and hash with the v6 code.
            def strip_length_statistics(value):
                if isinstance(value, dict):
                    if 'ab_comparison' in value:
                        comparison = value.pop('ab_comparison')
                        self.assertEqual(comparison['overall'][0]['applied'], 1)
                        for group in value['groups'] + value['platform_groups']:
                            self.assertEqual(group.pop('greeting_length'), len('synthetic'))
                            self.assertTrue(group.pop('label'))
                    for item in value.values():
                        strip_length_statistics(item)
                elif isinstance(value, list):
                    for item in value:
                        strip_length_statistics(item)
            strip_length_statistics(after)
            from test_dashboard import Document
            old_html = before.pop('dashboard_html')
            new_html = after.pop('dashboard_html')
            self.assertEqual(Document(old_html).metrics, Document(new_html).metrics)
            for heading in ('全量求职漏斗', '待本人回复', '自动运维'):
                self.assertIn(heading, new_html)
            for key in before:
                self.assertEqual(before[key],after[key],key)
            # Optional local evidence contains synthetic data only.
            evidence=os.environ.get('JOB_AGENT_PROJECTION_EVIDENCE')
            if evidence:
                target=Path(evidence);target.mkdir(parents=True,exist_ok=True)
                for name,data in [('before',before),('after',after)]:
                    (target/(name+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2))
