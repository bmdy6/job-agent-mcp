"""Read-only tailor projection and length-based greeting comparison."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import subprocess
import sys
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.dashboard_html import render
from job_agent.service.dashboard import collect, generate
from job_agent.store import Store
from job_agent.store.signals import cohorts, greeting_statistics, save_classification
from job_agent.tailor_graph import TailorWorkflow
from test_tiering_tailor import FakeLLM


class TailorDashboardABTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Settings(tiering={'enabled': True}, tailor={'enabled': True,
            'truth_sources': {'master_resume_path': '$JOB_AGENT_HOME/master.md'}})
        (self.home/'master.md').write_text('# 合成档案\n使用 Python 开发检索服务。\n')
        browser = patch('job_agent.tailor_graph.artifacts._export_pdf', return_value=None)
        browser.start()
        self.addCleanup(browser.stop)

    def test_pending_review_projection_redaction_and_backfill(self):
        job = dict(id=1, platform='boss', platform_job_id='synthetic', company='SYNTHETIC_COMPANY',
            title='<SYNTHETIC_TITLE>', city='SYNTHETIC_CITY', salary='8-15K',
            jd='Python 检索服务，需要开发和维护检索接口，负责离线回归测试，持续改进服务质量与团队协作。')
        with TailorWorkflow(self.cfg, client=FakeLLM()) as flow:
            run = flow.run(job, base_score=100)
            summary = json.loads(flow.db.execute('SELECT summary_json FROM tailor_summaries').fetchone()[0])
            self.assertEqual(summary['status'], 'pending_approval')
            self.assertEqual(summary['matched_facts'], 1)
            self.assertEqual(summary['gaps_count'], 1)
            flow.db.execute('DELETE FROM tailor_summaries')
            flow.db.commit()
        with TailorWorkflow(self.cfg) as flow:
            self.assertEqual(flow.db.execute('SELECT count(*) FROM tailor_summaries').fetchone()[0], 1)
        with Store() as store:
            before = (self.home/'tailor-state/state.sqlite3').read_bytes()
            data = collect(store, self.cfg, self.home)
            self.assertEqual(before, (self.home/'tailor-state/state.sqlite3').read_bytes())
            self.assertEqual(data['tailor_runs'][0]['run_id'], run['id'])
            html = render(data)
            for expected in ('定制待审与放行', '待人工审批', '匹配理由', '匹配事实 1', '缺口 1', 'target.pdf',
                             'job-agent tailor approve '+run['id'], '&lt;SYNTHETIC_TITLE&gt;'):
                self.assertIn(expected, html)
            public = render(data, redact=True)
            for secret in ('SYNTHETIC_COMPANY', 'SYNTHETIC_TITLE', 'SYNTHETIC_CITY', 'Python', '8-15K'):
                self.assertNotIn(secret, public)
            with TailorWorkflow(self.cfg) as flow:
                flow.approve(run['id'])
            html = render(collect(store, self.cfg, self.home))
            self.assertIn('已批准待投', html)
            self.assertIn('job-agent tailor deliver --id '+run['id'], html)

    def test_missing_and_legacy_tailor_database_are_read_only(self):
        with Store() as store:
            self.assertEqual(collect(store, self.cfg, self.home)['tailor_runs'], [])
            self.assertFalse((self.home/'tailor-state').exists())
            root = self.home/'tailor-state'
            root.mkdir()
            db = root/'state.sqlite3'
            with sqlite3.connect(db) as legacy:
                legacy.execute('CREATE TABLE tailor_runs(id TEXT, initial_json TEXT)')
                initial = dict(job=dict(id=1, platform='boss', title='Synthetic role'),
                    tiering=dict(tier='S', tier_score=99, match_points=['synthetic reason']))
                legacy.execute('INSERT INTO tailor_runs VALUES(?,?)', ('synthetic-run', json.dumps(initial)))
            before = db.read_bytes()
            data = collect(store, self.cfg, self.home)
            self.assertEqual(data['tailor_runs'][0]['tier_score'], 99)
            self.assertEqual(before, db.read_bytes())
            self.assertIn('定制待审与放行', render(data))
            output = Path(generate(self.home/'demo.html', redact=True))
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertIn("default-src 'none'", output.read_text())

    def test_ab_length_boundaries_empty_separation_and_existing_keys(self):
        with Store() as store:
            for n, length in enumerate((884, 451, 450, 350, 1, 0)):
                platform = 'nowcoder' if length in (350, 0) else 'boss'
                jid = store.upsert_job(platform=platform, platform_job_id=str(n))
                store.record_delivery(jid, status='sent', greeting='测'*length, created_at='2026-12-01T00:00:00Z')
                if length in (884, 350):
                    rid = store.add_reply(jid, message_id=str(n), direction='inbound', body='合成测试消息', occurred_at='2026-12-02T00:00:00Z')
                    save_classification(store, rid, dict(category='interview', confidence=1, source='rule', time_text='', form='unknown'))
            rows = cohorts(store)
            self.assertEqual([r['greeting_length'] for r in rows], [884, 451, 450, 350, 1, 0])
            stats = greeting_statistics(store)
            self.assertEqual(stats['total']['applied'], 6)
            ab = {r['bucket']: r for r in stats['ab_comparison']['overall']}
            self.assertEqual(ab['long_detailed']['applied'], 2)
            self.assertEqual(ab['short_concise']['applied'], 3)
            self.assertEqual(ab['empty']['applied'], 1)
            self.assertEqual(ab['long_detailed']['replied'], 1)
            self.assertEqual(ab['short_concise']['interview_invited'], 1)
            self.assertEqual(ab['long_detailed']['avg_length'], 667.5)
            self.assertEqual(ab['long_detailed']['min_length'], 451)
            self.assertEqual(ab['long_detailed']['max_length'], 884)
            self.assertEqual(ab['long_detailed']['reply_rate'], .5)
            self.assertIsNotNone(ab['long_detailed']['reply_ci95'])
            self.assertEqual(list(ab), ['long_detailed', 'short_concise', 'empty'])
            by_platform = stats['ab_comparison']['by_platform']
            self.assertEqual([(r['platform'], r['bucket']) for r in by_platform],
                             [('boss', 'long_detailed'), ('boss', 'short_concise'),
                              ('nowcoder', 'short_concise'), ('nowcoder', 'empty')])
            self.assertEqual({r['platform'] for r in by_platform if r['bucket'] == 'empty'}, {'nowcoder'})
            html = render(collect(store, self.cfg, self.home))
            self.assertIn('招呼语 A/B 转化率对比（884字详版 vs 350字一屏精炼版）', html)
            for label in ('884字·详版', '350字·一屏精炼版', '无招呼语/纯简历', 'Wilson'):
                self.assertIn(label, html)
            public = render(collect(store, self.cfg, self.home), redact=True)
            self.assertIn('884字·详版', public)
            self.assertNotIn('sha256:', public)

    def test_all_tiers_visible_s_first_and_batch_tokens_redacted(self):
        from job_agent.dashboard_html import redacted_data
        from job_agent.service.tailor import project_run
        rows = []
        for ident, tier, score in (('s-run', 'S', 85), ('a-run', 'A', 35)):
            rows.append(project_run(ident, dict(status='approved',
                job=dict(id=1, platform='boss'), tiering=dict(tier=tier, tier_score=score))))
            rows[-1]['batch_token'] = 'SECRET_CONFIRM_' + ident
        root = self.home/'tailor-state'
        root.mkdir()
        with sqlite3.connect(root/'state.sqlite3') as db:
            db.execute('CREATE TABLE tailor_summaries(summary_json TEXT)')
            db.executemany('INSERT INTO tailor_summaries VALUES(?)', [(json.dumps(r),) for r in rows])
        with Store() as store:
            data = collect(store, self.cfg, self.home)
        self.assertEqual([r['tier'] for r in data['tailor_runs']], ['S', 'A'])
        html = render(data)
        self.assertIn('S · 85分', html)
        self.assertIn('A · 35分', html)
        self.assertLess(html.index('s-run'), html.index('a-run'))
        masked = redacted_data(data)
        self.assertTrue(all(r['batch_token'] == '已隐藏' for r in masked['tailor_runs']))
        public = render(data, redact=True)
        self.assertNotIn('SECRET_CONFIRM_', public)
        self.assertEqual(data['tailor_runs'][0]['batch_token'], 'SECRET_CONFIRM_s-run')

    def test_dashboard_import_does_not_load_langgraph(self):
        subprocess.run([sys.executable, '-c', "import sys; from job_agent.service.dashboard import tailor_summaries; "
                        "assert not any(k.startswith('langgraph') for k in sys.modules)"], check=True)

    def test_pdf_readiness_tracks_disk_and_status_badges_remain_distinct(self):
        import hashlib
        from job_agent.service.tailor import project_run
        pdf = self.home/'target.pdf'
        pdf.write_bytes(b'%PDF-synthetic')
        rows = []
        for n, status in enumerate(('pending_approval', 'approved', 'blocked', 'rejected')):
            state = dict(status=status, job=dict(id=n, platform='boss', company='Synthetic', title='Synthetic', city='', salary=''),
                         tiering=dict(tier='S', tier_score=90), preview=dict(artifacts=dict(pdf=str(pdf))),
                         artifact_hashes=dict(pdf=hashlib.sha256(pdf.read_bytes()).hexdigest()))
            rows.append(project_run(str(n), state))
        rows.append({**rows[1], 'run_id': 'delivered', 'delivery_status': 'delivered'})
        root = self.home/'tailor-state'
        root.mkdir()
        with sqlite3.connect(root/'state.sqlite3') as db:
            db.execute('CREATE TABLE tailor_summaries(summary_json TEXT)')
            db.executemany('INSERT INTO tailor_summaries VALUES(?)', [(json.dumps(r),) for r in rows])
        with Store() as store:
            data = collect(store, self.cfg, self.home)
            self.assertTrue(all(r['pdf_ready'] for r in data['tailor_runs']))
            html = render(data)
            for status in ('待人工审批', '已批准待投', '阻断', '已驳回', '已投递'):
                self.assertIn(status, html)
            from test_dashboard import Document
            self.assertEqual(Document(html).remote_assets, [])
            pdf.write_bytes(b'tampered')
            self.assertFalse(any(r['pdf_ready'] for r in collect(store, self.cfg, self.home)['tailor_runs']))
