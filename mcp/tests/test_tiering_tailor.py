"""Offline contracts: configurable routing never grants a send capability."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from job_agent.config import Settings, load_config
from job_agent.service.settings import update_settings, get_settings


class TieringTests(unittest.TestCase):
    def test_defaults_and_settings_roundtrip(self):
        cfg = Settings()
        self.assertFalse(cfg.tiering.enabled)
        self.assertFalse(cfg.tailor.enabled)
        self.assertTrue(cfg.tailor.require_human_approval)
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            update_settings({'tiering.enabled': True, 'tiering.city_bonuses.苏州': 25,
                             'tailor.truth_sources.master_resume_path': home+'/master.md',
                             'tailor.truth_sources.knowledge_profile_paths': [home+'/profile.md'],
                             'tailor.output_dir': home+'/artifacts'}, confirm=True)
            self.assertTrue(load_config().tiering.enabled)
            self.assertEqual(load_config().tiering.city_bonuses['苏州'], 25)
            self.assertNotIn(home, str(get_settings('tailor')['settings']))

    def test_salary_guard_and_explanations(self):
        from job_agent.engine.tiering import evaluate
        cfg = Settings(tiering={'enabled': True, 'city_bonuses': {'苏州': 25},
                                'foreign_companies': ['Example'], 'hr_activity_bonuses': {'now': 12}})
        job = dict(city='苏州工业园区', salary='8-15K', company='Example China', jd='双休 Python', hr_activity='now')
        result = evaluate(job, cfg.tiering, base_score=30)
        self.assertEqual(result['tier'], 'S')
        self.assertEqual(result['tier_score'], 122)
        self.assertEqual(sum(result['score_breakdown'].values()), result['tier_score'])
        self.assertTrue(result['match_points'])
        for salary in ('30-50K', '4-7K', '8-30K', '8千-30千', '8k-30k', '面议', '200元/天'):
            with self.subTest(salary=salary):
                self.assertEqual(evaluate({**job, 'salary': salary}, cfg.tiering, base_score=100)['tier'], 'A')
        self.assertEqual(evaluate(job, Settings().tiering, base_score=100)['tier'], 'A')


class FakeLLM:
    def __init__(self, failures=0, fabricate=False):
        self.failures = failures
        self.fabricate = fabricate
        self.calls = []

    def __call__(self, stage, data):
        self.calls.append((stage, data))
        if stage == 'analyze_jd':
            return {'requirements': ['Python'], 'matches': [{'requirement': 'Python', 'fact_id': data['facts'][0]['id']}], 'gaps': ['英语待核验']}
        if stage == 'tailor_artifacts':
            ids = [f['id'] for f in data['facts']]
            content_ids = [f['id'] for f in data['facts'] if not f.get('heading_level')]
            return {'resume_fact_ids': ids, 'greeting_fact_ids': content_ids[:1],
                    **({'resume_markdown': '熟练 Rust，业绩提升999%'} if self.fabricate else {})}
        if stage == 'draft_greeting':
            return {'body': '我想应聘贵公司的岗位。我使用 Python 开发过检索服务。希望有机会进一步沟通。'}
        if stage == 'critic_grounding':
            passed = self.failures <= 0
            self.failures -= 1
            return {'passed': passed, 'feedback': [] if passed else ['请重新排序事实']}
        raise AssertionError(stage)


class TailorFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=self.tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        # Offline tests must never launch a browser installed on the test host.
        browser = patch('shutil.which', return_value=None)
        browser.start()
        self.addCleanup(browser.stop)
        (self.home/'master.md').write_text('# 示例候选人\n使用 Python 开发检索服务。\n负责离线回归测试。\n电话：13812345678\n')
        self.cfg = Settings(tailor={'enabled': True, 'truth_sources': {'master_resume_path': '$JOB_AGENT_HOME/master.md'}})
        self.job = dict(id=7, platform='boss', platform_job_id='synthetic', title='AI工程师', company='Example',
                        jd='Python 检索服务', city='苏州', salary='8-15K', hr_name='王女士', hr_title='总监')

    def workflow(self, client=None):
        from job_agent.tailor_graph import TailorWorkflow
        return TailorWorkflow(self.cfg, client=client or FakeLLM())


class TailorTests(TailorFixture):
    def fake_pdf(self, command, **kwargs):
        path = next(arg.split('=', 1)[1] for arg in command if arg.startswith('--print-to-pdf='))
        Path(path).write_bytes(b'%PDF-1.7\nsynthetic resume\n%%EOF\n')
        return subprocess.CompletedProcess(command, 0)

    def test_pdf_export_command_and_persistent_approval(self):
        # Exercise spaces and Chinese in both the executable and file URI.
        self.cfg.tailor.output_dir = str(self.home/'中文 简历')
        chrome = '/offline/Google Chrome'
        with patch.dict(os.environ, JOB_AGENT_CHROME_BIN=chrome), \
                patch('shutil.which', side_effect=lambda name: chrome if name == chrome else None), \
                patch('subprocess.run', side_effect=self.fake_pdf) as export:
            with self.workflow() as flow:
                run = flow.run(self.job)
                self.assertFalse(run['deliverable'])
            with self.workflow() as flow:
                approved = flow.approve(run['id'])
                self.assertTrue(approved['deliverable'])
                self.assertEqual(flow.approve(run['id'])['status'], 'approved')
        paths = approved['preview']['artifacts']
        self.assertEqual(set(paths), {'markdown', 'html', 'pdf'})
        self.assertEqual(Path(paths['pdf']).name, 'target.pdf')
        self.assertTrue(Path(paths['pdf']).read_bytes().startswith(b'%PDF-'))
        export.assert_called_once()
        command = export.call_args.args[0]
        self.assertEqual(command[0], chrome)
        for flag in ('--headless=new', '--disable-gpu', '--no-pdf-header-footer'):
            self.assertIn(flag, command)
        self.assertEqual(command[-1], Path(paths['html']).resolve().as_uri())
        self.assertEqual(export.call_args.kwargs['timeout'], 30)
        self.assertTrue(export.call_args.kwargs['check'])
        document = Path(paths['html']).read_text()
        self.assertIn('@page { size: A4; margin: 14mm; }', document)

    def test_missing_chrome_warns_and_workflow_can_be_approved(self):
        with patch('subprocess.run') as export, \
                self.assertLogs('job_agent.tailor_graph.artifacts', level='WARNING'):
            with self.workflow() as flow:
                run = flow.run(self.job)
                self.assertEqual(run['status'], 'pending_approval')
                self.assertEqual(set(run['preview']['artifacts']), {'markdown', 'html'})
                self.assertTrue(flow.approve(run['id'])['deliverable'])
        export.assert_not_called()

    def test_pdf_browser_discovery(self):
        from job_agent.tailor_graph.artifacts import write_artifacts
        browsers = ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser',
                    'microsoft-edge', 'microsoft-edge-stable',
                    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
                    '/Applications/Chromium.app/Contents/MacOS/Chromium',
                    '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge')
        for index, browser in enumerate(browsers):
            with self.subTest(browser=browser), \
                    patch.dict(os.environ, JOB_AGENT_CHROME_BIN='', CHROME_BIN=''), \
                    patch('shutil.which', side_effect=lambda name: browser if name == browser else None), \
                    patch('subprocess.run', side_effect=self.fake_pdf) as export:
                paths, _ = write_artifacts(self.home, str(index), {'markdown': '简历', 'html': '<p>简历</p>'})
                self.assertIn('pdf', paths)
                self.assertEqual(export.call_args.args[0][0], browser)

    def test_pdf_failure_warns_and_preserves_text_artifacts(self):
        for failure in (subprocess.TimeoutExpired('chrome', 30),
                        subprocess.CalledProcessError(1, 'chrome'), OSError('cannot start'), None):
            with self.subTest(failure=failure), patch('shutil.which', return_value='/offline/chrome'), \
                    patch('subprocess.run', side_effect=failure), \
                    self.assertLogs('job_agent.tailor_graph.artifacts', level='WARNING'):
                with self.workflow() as flow:
                    run = flow.run({**self.job, 'company': str(failure)})
                    self.assertEqual(run['status'], 'pending_approval')
                    self.assertEqual(set(run['preview']['artifacts']), {'markdown', 'html'})
                    self.assertTrue(flow.approve(run['id'])['deliverable'])

    def test_invalid_or_partial_export_never_reuses_existing_pdf(self):
        from job_agent.tailor_graph.artifacts import write_artifacts
        folder = self.home/'stale'
        folder.mkdir()
        (folder/'target.pdf').write_bytes(b'%PDF-1.7\nstale')
        def invalid(command, **kwargs):
            output = next(arg.split('=', 1)[1] for arg in command if arg.startswith('--print-to-pdf='))
            Path(output).write_bytes(b'partial')
            if timeout:
                raise subprocess.TimeoutExpired(command, 30)
            return subprocess.CompletedProcess(command, 0)
        for timeout in (False, True):
            with self.subTest(timeout=timeout), patch('shutil.which', return_value='/offline/chrome'), \
                    patch('subprocess.run', side_effect=invalid), \
                    self.assertLogs('job_agent.tailor_graph.artifacts', level='WARNING'):
                paths, hashes = write_artifacts(self.home, 'stale', {'markdown': '简历', 'html': '<p>简历</p>'})
                self.assertNotIn('pdf', paths)
                self.assertNotIn('pdf', hashes)

    def test_pdf_export_rejects_existing_symlink(self):
        from job_agent.tailor_graph.artifacts import write_artifacts
        folder = self.home/'symlink'
        folder.mkdir()
        (folder/'target.pdf').symlink_to(self.home/'master.md')
        with self.assertRaisesRegex(ValueError, 'artifact_symlink'):
            write_artifacts(self.home, 'symlink', {'markdown': '简历', 'html': '<p>简历</p>'})
        self.assertIn('示例候选人', (self.home/'master.md').read_text())

    def test_pdf_tampering_or_deletion_blocks_approval(self):
        with patch('shutil.which', return_value='/offline/chrome'), \
                patch('subprocess.run', side_effect=self.fake_pdf):
            with self.workflow() as flow:
                for approved_first in (False, True):
                    for change in ('tamper', 'delete', 'symlink'):
                        with self.subTest(approved_first=approved_first, change=change):
                            run = flow.run({**self.job, 'company': f'{approved_first}-{change}'})
                            if approved_first:
                                flow.approve(run['id'])
                            pdf = Path(run['preview']['artifacts']['pdf'])
                            if change == 'tamper':
                                pdf.write_bytes(b'changed')
                            else:
                                pdf.unlink()
                                if change == 'symlink':
                                    pdf.symlink_to(run['preview']['artifacts']['markdown'])
                            with self.assertRaises((ValueError, FileNotFoundError)):
                                flow.approve(run['id'])

    def test_only_groups_with_selected_content_are_rendered(self):
        (self.home/'master.md').write_text('# 示例候选人\n## 工作经历\n### **示例公司****开发工程师**\n'
                                         '- 使用 Python 开发检索服务。\n### 未选公司 | 测试工程师\n'
                                         '- 负责离线回归测试。\n## 项目经历\n### 空壳项目\n')
        client = FakeLLM()
        def select(stage, data):
            if stage == 'tailor_artifacts':
                ids = [f['id'] for f in data['facts'] if f['text'] != '负责离线回归测试。']
                evidence = [f['id'] for f in data['facts'] if f['text'] == '使用 Python 开发检索服务。']
                return {'resume_fact_ids': ids, 'greeting_fact_ids': evidence}
            return client(stage, data)
        with self.workflow(select) as flow:
            run = flow.run(self.job)
        self.assertEqual(run['status'], 'pending_approval')
        for kind, path in run['preview']['artifacts'].items():
            text = Path(path).read_text()
            self.assertIn('示例公司 · 开发工程师', text)
            self.assertIn('使用 Python 开发检索服务', text)
            for empty in ('未选公司', '项目经历', '空壳项目'):
                self.assertNotIn(empty, text, kind)

    def test_revision_reselects_and_rewrites_using_feedback_and_jd(self):
        client = FakeLLM(failures=1)
        def revise(stage, data):
            if stage == 'tailor_artifacts' and data.get('feedback'):
                self.assertEqual(data['job']['jd'], self.job['jd'])
                self.assertTrue(data['previous_artifacts']['greeting'])
                ids = [f['id'] for f in data['facts'] if f['text'] == '负责离线回归测试。']
                return {'resume_fact_ids': ids, 'greeting_fact_ids': ids}
            if stage == 'draft_greeting':
                self.assertEqual(data['job']['jd'], self.job['jd'])
                self.assertEqual(len(data['facts']), 1)
                if data['feedback']:
                    self.assertIn('请重新排序事实', data['feedback'])
                    return {'body': '我想应聘贵公司的岗位。我负责过离线回归测试。希望有机会进一步沟通。'}
            return client(stage, data)
        with self.workflow(revise) as flow:
            run = flow.run(self.job)
        self.assertEqual(run['status'], 'pending_approval')
        self.assertEqual(run['revisions'], 1)
        self.assertIn('我负责过离线回归测试。', run['preview']['greeting'])
        self.assertNotIn('Python', Path(run['preview']['artifacts']['markdown']).read_text())

    def test_greeting_failure_uses_deterministic_grounded_prose(self):
        from job_agent.service.model_requests import ProviderRejected, ProviderUnknown
        client = FakeLLM()
        for index, failure in enumerate((RuntimeError('offline'), ProviderRejected('offline'), ProviderUnknown('offline'), None)):
            def offline(stage, data):
                if stage == 'draft_greeting':
                    if failure:
                        raise failure
                    return {'body': 42}
                return client(stage, data)
            with self.workflow(offline) as flow:
                run = flow.run({**self.job, 'company': str(index)})
            greeting = run['preview']['greeting']
            self.assertEqual(run['status'], 'pending_approval')
            self.assertTrue(greeting.startswith('王总您好，'))
            self.assertEqual(greeting.count('。'), 3)
            self.assertIn('使用 Python 开发检索服务', greeting)
            self.assertNotIn('示例候选人', greeting)

    def test_greeting_sentence_and_length_checks_fail_closed(self):
        client = FakeLLM()
        for body in ('没有完整句子', '一句。二句。', '王总您好！一句。二句。',
                     '一句。二句。三句。未完成', '一句。二句。三句。四句。五句。六句。',
                     '我想应聘。' + '很长' * 200 + '。希望沟通。',
                     '我想应聘。电话13812345678。希望沟通。'):
            def invalid(stage, data):
                return {'body': body} if stage == 'draft_greeting' else client(stage, data)
            with self.workflow(invalid) as flow:
                run = flow.run({**self.job, 'company': str(len(body))})
            self.assertEqual(run['status'], 'blocked', body)
            self.assertFalse(run['preview'])

    def test_persistent_interrupt_and_explicit_approval(self):
        with self.workflow() as flow:
            run = flow.run(self.job)
            self.assertEqual(run['status'], 'pending_approval')
            self.assertFalse(run['deliverable'])
            self.assertNotIn('13812345678', str(run))
            ident = run['id']
        with self.workflow() as flow:
            self.assertEqual(flow.run(self.job)['id'], ident)
            self.assertEqual(len(flow.list()), 1)
            approved = flow.approve(ident)
            self.assertEqual(approved['status'], 'approved')
            self.assertTrue(approved['deliverable'])
            self.assertTrue(approved['preview']['greeting'].startswith('王总您好，'))
            paths = approved['preview']['artifacts']
            self.assertEqual(set(paths), {'markdown', 'html'})
            self.assertIn('@media print', Path(paths['html']).read_text())
            self.assertNotIn('13812345678', Path(paths['markdown']).read_text())
            self.assertEqual(flow.approve(ident)['status'], 'approved')

    def test_critic_two_revisions_then_review(self):
        client = FakeLLM(failures=2)
        with self.workflow(client) as flow:
            run = flow.run(self.job)
            self.assertEqual(run['status'], 'pending_approval')
            self.assertEqual(run['revisions'], 2)
        calls = [data for stage, data in client.calls if stage == 'tailor_artifacts']
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[-1]['feedback'])

    def test_untrusted_fabrication_cannot_reach_review_or_approval(self):
        with self.workflow(FakeLLM(fabricate=True)) as flow:
            run = flow.run(self.job)
            self.assertEqual(run['status'], 'blocked')
            self.assertEqual(run['revisions'], 2)
            with self.assertRaises(ValueError):
                flow.approve(run['id'])

    def test_reject_persists_and_cannot_be_approved(self):
        with self.workflow() as flow:
            run = flow.run(self.job)
        with self.workflow() as flow:
            rejected = flow.reject(run['id'], feedback='不投这家公司')
            self.assertEqual(rejected['status'], 'rejected')
            self.assertFalse(rejected['deliverable'])
            with self.assertRaises(ValueError):
                flow.approve(run['id'])
            self.assertEqual(flow.run(self.job)['status'], 'rejected')

    def test_approval_setting_never_bypasses_human_gate(self):
        self.cfg.tailor.require_human_approval = False
        with self.workflow() as flow:
            self.assertEqual(flow.run(self.job)['status'], 'pending_approval')

    def test_missing_truth_fails_closed(self):
        self.cfg.tailor.truth_sources.master_resume_path = ''
        with self.workflow() as flow, self.assertRaises(ValueError):
            flow.run(self.job)

    def test_modified_artifact_cannot_be_approved(self):
        with self.workflow() as flow:
            run = flow.run(self.job)
            Path(run['preview']['artifacts']['markdown']).write_text('伪造经历')
            with self.assertRaises(ValueError):
                flow.approve(run['id'])

class IntegrationTests(TailorFixture):
    def test_daily_routes_s_before_quota_and_preserves_a_priority(self):
        from job_agent.store import SQLiteDeliveryStore
        from job_agent.config.tiering import TieringSettings
        self.cfg.tiering = TieringSettings(enabled=True, city_bonuses={'苏州': 25}, hr_activity_bonuses={'刚刚活跃': 20})
        self.cfg.engine = Settings(engine={'platforms': {'boss': {'enabled': True, 'greeting_max_length': 200, 'daily_limit': 2}}}).engine
        with SQLiteDeliveryStore(self.home/'jobs.sqlite3', dry_run=False) as store:
            common = dict(platform='boss', title='AI', city='苏州', jd='双休', url='https://example.test/job')
            s = store.upsert_job(platform_job_id='s', company='Example S', salary='8-15K', legacy_score=60, **common)
            low = store.upsert_job(platform_job_id='low', company='Example Low', salary='30-50K', legacy_score=40, hr_activity='unknown', **common)
            active = store.upsert_job(platform_job_id='active', company='Example Active', salary='30-50K', legacy_score=35, hr_activity='now', **common)
            diverted = []
            chosen = store.daily_candidates(self.cfg.engine, cutoff=999, tiering=self.cfg.tiering, tailor_candidates=diverted)
            self.assertEqual([j['id'] for j in chosen], [active, low])
            self.assertEqual([j['id'] for j in diverted], [s])
            self.assertEqual(store.connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0], 7)
            from job_agent.service.tailor import route_jobs
            results = route_jobs(diverted, self.cfg, client=FakeLLM())
            self.assertEqual(results[0]['status'], 'pending_approval')
            self.assertEqual(store.connection.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0], 0)
            self.cfg.tailor.enabled = False
            self.assertEqual(route_jobs(diverted, self.cfg)[0]['status'], 'disabled_held')

    def test_daily_never_previews_s_even_if_tailor_fails(self):
        from job_agent.service.daily import daily_once
        from job_agent.store import SQLiteDeliveryStore
        from job_agent.engine.models import Status, Reason
        self.cfg = Settings(daily={'enabled': True, 'collect_enabled': False, 'deliver_enabled': True},
                            tiering={'enabled': True, 'city_bonuses': {'苏州': 25}},
                            engine={'dry_run': False, 'live_send_enabled': True, 'platforms': {'boss': {'enabled': True, 'greeting_max_length': 200, 'daily_limit': 2}}})
        self.cfg.followup.enabled = False
        with SQLiteDeliveryStore(self.home/'jobs.sqlite3', dry_run=False) as store:
            s = store.upsert_job(platform='boss', platform_job_id='s', url='https://example.test/s', company='S', title='AI', city='苏州', salary='8-15K', legacy_score=80)
            a = store.upsert_job(platform='boss', platform_job_id='a', url='https://example.test/a', company='A', title='AI', salary='30-50K')
            attempted = []
            def confirm(store, cfg, token, **kwargs):
                store.confirm_batch(token, config=cfg.engine.model_dump(), daily=True)
                store.prepare_run(cfg.engine.model_dump(), batch_token=token)
                for job in store.execution_jobs(token):
                    attempted.append(store.identity(job)['id'])
                    store.update(job, Status.SENT, Reason.NONE)
                store.complete_batch(token)
            with patch('job_agent.service.daily.resume_block_reason', return_value=None), patch('job_agent.service.safety.try_auto_resume_paused_platforms', return_value={}):
                result = daily_once(config=self.cfg, confirm_fn=confirm)
            self.assertEqual(attempted, [a], result)
            self.assertNotIn(s, result['selected'])
            self.assertEqual(result['tailor'][0]['status'], 'disabled_held')

    def test_monitor_hook_configured_and_deduplicated_without_notifications(self):
        from job_agent.monitor import Monitor
        from job_agent.browser.base import FakeBrowser
        from job_agent.platforms.base import ReplyEvent
        from job_agent.store import Store
        from job_agent.service.tailor import route_jobs
        import time
        with Store() as store:
            jid = store.upsert_job(platform='boss', platform_job_id='synthetic', company='Example', title='AI')
            store.record_delivery(jid, status='sent')
            class Source:
                platform = 'boss'
                def fetch(self, space, **kwargs):
                    return [ReplyEvent('boss', 'resume-message', 'synthetic', 'Example', 'AI', 'incoming', '请发一份简历', time.time(), 'https://example.test/chat')]
            client = FakeLLM()
            def offline_route(jobs, cfg, **kwargs):
                return route_jobs(jobs, cfg, client=client)
            with patch('job_agent.service.tailor.route_jobs', side_effect=offline_route):
                first = Monitor(FakeBrowser(), [Source()], store, self.cfg).poll_once()
                second = Monitor(FakeBrowser(), [Source()], store, self.cfg).poll_once()
            self.assertEqual(first['platforms']['boss']['tailor'][0]['status'], 'pending_approval')
            self.assertEqual(second['platforms']['boss']['tailor'][0]['id'], first['platforms']['boss']['tailor'][0]['id'])
            self.assertEqual(len([stage for stage, _ in client.calls if stage == 'tailor_artifacts']), 1)
            self.assertEqual(store.connection.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0], 1)

    def test_monitor_loader_keeps_tailor_settings(self):
        from job_agent.monitor.config import load_settings
        (self.home/'config.yaml').write_text('tailor:\n  enabled: true\n  truth_sources:\n    master_resume_path: $JOB_AGENT_HOME/master.md\ntiering:\n  enabled: true\n')
        cfg, _ = load_settings()
        self.assertTrue(cfg.tailor.enabled)
        self.assertTrue(cfg.tiering.enabled)

    def test_checkpoint_resumes_after_client_failure(self):
        client = FakeLLM()
        failed = False
        def fail_once(stage, data):
            nonlocal failed
            if stage == 'tailor_artifacts' and not failed:
                failed = True
                raise RuntimeError('synthetic_failure')
            return client(stage, data)
        with self.workflow(fail_once) as flow, self.assertRaises(RuntimeError):
            flow.run(self.job)
        with self.workflow(client) as flow:
            self.assertEqual(flow.run(self.job)['status'], 'pending_approval')
        self.assertEqual(sum(stage == 'analyze_jd' for stage, _ in client.calls), 1)

    def test_no_paid_client_in_testing_mode(self):
        from job_agent.service.tailor import route_jobs
        with patch('job_agent.service.model_requests.request_completion') as transport:
            result = route_jobs([self.job], self.cfg)
        self.assertEqual(result[0]['status'], 'tailor_error_held')
        transport.assert_not_called()

    def test_invalid_ids_or_overlong_greeting_blocked(self):
        for selection in ({'resume_fact_ids': ['made-up'], 'greeting_fact_ids': ['made-up']},
                          {'resume_fact_ids': [], 'greeting_fact_ids': []}):
            def client(stage, data):
                return selection if stage == 'tailor_artifacts' else FakeLLM()(stage, data)
            with self.workflow(client) as flow:
                self.assertEqual(flow.run({**self.job, 'id': self.job['id']+len(str(selection))})['status'], 'blocked')

    def test_cli_list_approve_reject_local_only(self):
        from job_agent.cli import main
        import contextlib
        import io
        import json
        with self.workflow() as flow:
            run = flow.run(self.job)
        (self.home/'config.yaml').write_text('tailor:\n  enabled: true\n  truth_sources:\n    master_resume_path: $JOB_AGENT_HOME/master.md\n')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(['tailor', 'list']), 0)
            self.assertEqual(main(['tailor', 'approve', run['id']]), 0)
        self.assertTrue(json.loads(output.getvalue().splitlines()[-1])['deliverable'])

class GuardTests(TailorFixture):
    def test_full_salary_range_and_raw_activity_keywords(self):
        from job_agent.engine.tiering import evaluate
        cfg = Settings(tiering={'enabled': True, 's_tier_min_score': 1, 'hr_activity_bonuses': {'刚刚活跃': 12}}).tiering
        for salary in ('8千-15千', '8-15k', '8000-15000元', '9.6-18万/年', '0.8-1.5万'):
            self.assertTrue(evaluate({'salary': salary, 'hr_activity_raw': '刚刚活跃'}, cfg)['salary_in_sweet_spot'], salary)
        result = evaluate({'salary': '8-15k', 'hr_activity_raw': '刚刚活跃'}, cfg)
        self.assertEqual(result['score_breakdown'].get('hr_activity'), 12)
        for jd in ('非双休', '无双休', '单双休', '大小周'):
            self.assertNotIn('weekend', evaluate({'salary': '8-15k', 'jd': jd}, cfg)['score_breakdown'])

    def test_unknown_critic_reply_and_exhaustion_fail_closed(self):
        for response in ({'passed': 'true', 'feedback': []}, {'passed': False, 'feedback': []}):
            client = FakeLLM()
            def malformed(stage, data):
                return response if stage == 'critic_grounding' else client(stage, data)
            with self.workflow(malformed) as flow:
                self.assertEqual(flow.run({**self.job, 'company': str(response)})['status'], 'blocked')

    def test_new_truth_requires_new_review_and_html_is_escaped(self):
        with self.workflow() as flow:
            run = flow.run(self.job)
            with (self.home/'master.md').open('a') as handle:
                handle.write('参与 <script>alert(1)</script> 渲染测试。\n')
            with self.assertRaises(ValueError):
                flow.approve(run['id'])
            new = flow.run(self.job)
            self.assertNotEqual(new['id'], run['id'])
            html = Path(new['preview']['artifacts']['html']).read_text()
            self.assertNotIn('<script>', html)
            self.assertIn('&lt;script&gt;', html)

    def test_truth_yaml_and_privacy_and_no_implicit_files(self):
        (self.home/'facts.yaml').write_text('facts:\n  - 负责可复用组件。\n  - 联系13812345678号码\napi_key: fixture-value\n')
        self.cfg.tailor.truth_sources.greeting_facts_path = '$JOB_AGENT_HOME/facts.yaml'
        with self.workflow() as flow:
            run = flow.run(self.job)
            content = Path(run['preview']['artifacts']['markdown']).read_text()
            self.assertIn('负责可复用组件', content)
            self.assertNotIn('13812345678', content)
            self.assertNotIn('fixture-value', content)

    def test_greeting_length_requires_revision_without_truncation(self):
        self.cfg.engine = Settings(engine={'platforms': {'boss': {'greeting_max_length': 5}}}).engine
        with self.workflow() as flow:
            run = flow.run(self.job)
            self.assertEqual(run['status'], 'blocked')
            self.assertFalse(run['preview'])

    def test_manual_and_daily_views_share_same_run(self):
        with self.workflow() as flow:
            manual = flow.run(self.job)
            annotated = {**self.job, 'tier': 'S', 'tier_score': 100, 'score_breakdown': {'jd_score': 50}}
            self.assertEqual(flow.run(annotated)['id'], manual['id'])

    def test_no_langchain_or_community_package(self):
        from importlib.metadata import PackageNotFoundError, version
        self.assertTrue(version('langgraph'))
        for package in ('langchain', 'langchain-community'):
            with self.assertRaises(PackageNotFoundError):
                version(package)

    def test_resume_before_initial_checkpoint(self):
        with self.workflow() as flow:
            with patch.object(flow, '_invoke', side_effect=RuntimeError('synthetic_crash')), self.assertRaises(RuntimeError):
                flow.run(self.job)
        with self.workflow() as flow:
            self.assertEqual(flow.run(self.job)['status'], 'pending_approval')

    def test_daily_summary_contains_redacted_review_preview(self):
        from job_agent.service.daily import delivery_message
        with self.workflow() as flow:
            run = flow.run(self.job)
        _, text = delivery_message({'status': 'completed', 'delivery': {}, 'today_success': {},
                                    'next_resume_at': None, 'tailor': [run]})
        self.assertIn(run['id'], text)
        self.assertIn(run['preview']['greeting'], text)
        self.assertNotIn('13812345678', text)

    def test_routed_client_uses_existing_named_model_and_budget(self):
        from job_agent.tailor_graph.client import RoutedClient
        self.cfg.llm = Settings(llm={'models': {'private': {'model': 'fake-tailor'}},
                                    'draft_reply': {'model_ref': 'private'}}).llm
        response = {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"requirements": [], "matches": [], "gaps": []}'}}]}
        with patch.dict(os.environ, JOB_AGENT_TESTING=''), patch('job_agent.tailor_graph.client.ModelRequest') as request:
            request.return_value.reserve.return_value = ('fake-call', '')
            request.return_value.complete.return_value = (response, {})
            result = RoutedClient(self.cfg, 'test-run')('analyze_jd', {'facts': []})
            self.assertEqual(result['gaps'], [])
            self.assertEqual(request.call_args.args[1], 'draft_reply')
            self.assertEqual(request.return_value.complete.call_args.args[0]['model'], 'fake-tailor')

    def test_settings_private_paths_still_require_exact_readback(self):
        from job_agent.service import settings
        original = settings.atomic_write
        wrong_once = True
        def corrupt(path, content, mode=0o600):
            nonlocal wrong_once
            if path.name == 'config.yaml' and wrong_once:
                wrong_once = False
                content = content.replace(b'master.md', b'wrong.md')
            return original(path, content, mode)
        with patch('job_agent.service.settings.atomic_write', side_effect=corrupt), self.assertRaises(ValueError):
            update_settings({'tailor.truth_sources.master_resume_path': '$JOB_AGENT_HOME/master.md'}, confirm=True)
        self.assertFalse((self.home/'config.yaml').exists())

    def test_monitor_load_settings_allows_zhilian_send_message_when_tailor_enabled(self):
        from job_agent.monitor.config import _select_monitor
        from job_agent.config import Settings
        raw = {
            'tailor': {'enabled': True},
            'engine': {'platforms': {'zhilian': {'greeting_mode': 'send_message', 'greeting_max_length': 1000}}},
        }
        cfg = Settings.model_validate(_select_monitor(raw))
        self.assertEqual(cfg.engine.platforms['zhilian'].greeting_mode, 'send_message')
        self.assertEqual(cfg.engine.platforms['zhilian'].greeting_max_length, 1000)
