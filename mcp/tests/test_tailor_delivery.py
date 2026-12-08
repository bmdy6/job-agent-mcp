"""P1-2 uses synthetic truth, fake PDF export and the real offline delivery engine."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.store import SQLiteDeliveryStore
from job_agent.tailor_graph import TailorWorkflow
from test_tiering_tailor import FakeLLM


class TailorDeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)
        (self.home/'master.md').write_text('# 合成档案\n使用 Python 开发检索服务。\n负责离线回归测试。\n')
        self.cfg = Settings(tiering={'enabled': True, 's_tier_min_score': 1},
            tailor={'enabled': True, 'truth_sources': {'master_resume_path': '$JOB_AGENT_HOME/master.md'}},
            engine={'prepend_hr_name': True, 'platforms': {
                'boss': {'enabled': True, 'greeting': '默认正文', 'greeting_max_length': 1000, 'interval_seconds': 0},
                'zhilian': {'enabled': True, 'greeting_mode': 'send_message', 'greeting': '默认正文',
                            'greeting_max_length': 1000, 'interval_seconds': 0},
                '51job': {'enabled': True, 'greeting_mode': 'none', 'greeting_max_length': 1000,
                          'attachment_name': 'synthetic.pdf', 'interval_seconds': 0},
                'nowcoder': {'enabled': True, 'greeting_mode': 'none', 'greeting_max_length': 1000, 'interval_seconds': 0}}})
        self.store = SQLiteDeliveryStore(self.home/'offline.sqlite3')
        self.addCleanup(self.store.close)
        pdf = patch('job_agent.tailor_graph.artifacts._export_pdf', side_effect=self.pdf)
        pdf.start()
        self.addCleanup(pdf.stop)

    @staticmethod
    def pdf(path):
        content = b'%PDF-1.7\nsynthetic\n%%EOF'
        path.with_suffix('.pdf').write_bytes(content)
        return content

    def create(self, platform='boss', *, approve=True, suffix='1', base_score=100):
        site_id = str(len(self.store.list_jobs())+1) if platform in {'51job', 'nowcoder'} else 'synthetic'+suffix
        urls = {'boss': f'https://www.zhipin.com/job_detail/synthetic{suffix}.html',
                'zhilian': f'https://jobs.zhaopin.com/{site_id}.htm',
                '51job': f'https://jobs.51job.com/all/{site_id}.html',
                'nowcoder': f'https://www.nowcoder.com/jobs/detail/{site_id}'}
        jid = self.store.upsert_job(platform=platform, platform_job_id=site_id,
            url=urls[platform], company='Synthetic '+suffix, title='Synthetic role', city='苏州', salary='8-15K',
            jd='Python 检索服务，需要开发和维护检索接口，负责离线回归测试，持续改进服务质量与团队协作。')
        with TailorWorkflow(self.cfg, client=FakeLLM()) as flow:
            run = flow.run(self.store.get_job(jid), base_score=base_score)
            if approve:
                run = flow.approve(run['id'])
        return run

    def preview(self, *runs):
        from job_agent.service.tailor import delivery_preview
        return delivery_preview(self.store, self.cfg, [r['id'] for r in runs])

    def test_approve_preview_confirm_closes_independent_batch(self):
        run = self.create()
        self.assertEqual(self.store.records(), [])
        preview = self.preview(run)
        token = preview['batch_token']
        batch = self.store.get_batch(token)
        self.assertEqual(batch['status'], 'pending')
        self.assertEqual(batch['greetings']['boss'], '默认正文')
        item = preview['jobs'][0]
        self.assertEqual(item['pdf_sha256'], hashlib.sha256(Path(item['pdf_path']).read_bytes()).hexdigest())
        self.assertEqual(item['pdf_delivery'], 'manual_upload_required')
        self.assertIn('--confirm '+token, preview['confirm_command'])
        self.assertEqual(batch['attachment_name'], '')
        from job_agent.service.deliver import confirm
        text = confirm(self.store, self.cfg, token)
        self.assertIn('target.pdf', text)
        self.assertIn('S 级', text)
        self.assertIn('手动', text)
        self.assertEqual(self.store.get_batch(token)['status'], 'executed')
        deliveries = self.store.list_deliveries(run['job_id'])
        self.assertEqual(deliveries[-1]['status'], 'sent')
        self.assertEqual(deliveries[-1]['greeting'], item['greeting'])
        self.assertEqual(deliveries[-1]['attachment_name'], '')
        with self.assertRaises(ValueError):
            self.preview(run)
        with sqlite3.connect(self.home/'tailor-state/state.sqlite3') as db:
            self.assertEqual(db.execute('SELECT status FROM tailor_deliveries WHERE run_id=?', (run['id'],)).fetchone()[0], 'delivered')
        self.assertEqual(self.store.schema_version, 7)

    def test_pending_preview_can_be_replaced_after_config_change(self):
        from job_agent.service.deliver import confirm
        run = self.create()
        old = self.preview(run)['batch_token']
        self.cfg.engine.platforms['boss'].greeting = '更新后的默认正文'
        self.cfg = Settings.model_validate(self.cfg.model_dump())
        new = self.preview(run)['batch_token']
        self.assertNotEqual(old, new)
        self.assertEqual(self.store.get_batch(old)['status'], 'pending')
        with TailorWorkflow(self.cfg) as flow:
            self.assertEqual(flow.delivery_link(run['id'])['batch_token'], new)
        with self.assertRaisesRegex(ValueError, 'unlinked'):
            confirm(self.store, self.cfg, old)
        confirm(self.store, self.cfg, new)
        with self.assertRaises(ValueError):
            self.preview(run)

    def test_confirmed_batch_blocks_repreview_even_with_pending_link(self):
        run = self.create()
        token = self.preview(run)['batch_token']
        self.store.confirm_batch(token, config=self.cfg.engine.model_dump())
        with TailorWorkflow(self.cfg) as flow:
            self.assertEqual(flow.delivery_link(run['id'])['status'], 'pending')
        with self.assertRaisesRegex(ValueError, 'already_bound'):
            self.preview(run)

    def test_approved_a_tier_can_preview_and_deliver(self):
        from job_agent.service.deliver import confirm
        self.cfg.tiering.s_tier_min_score = 1000
        run = self.create(base_score=0, approve=False)
        with self.assertRaisesRegex(ValueError, 'requires_approval'):
            self.preview(run)
        with TailorWorkflow(self.cfg) as flow:
            flow.approve(run['id'])
            self.assertEqual(flow.approved_for_delivery(run['id'])['tiering']['tier'], 'A')
        token = self.preview(run)['batch_token']
        confirm(self.store, self.cfg, token)
        self.assertEqual(self.store.list_deliveries(run['job_id'])[-1]['status'], 'sent')

    def test_daily_reads_tailor_bindings_once_for_all_jobs(self):
        run = self.create()
        self.preview(run)
        self.create(suffix='other')
        queries = []
        self.store.connection.set_trace_callback(queries.append)
        try:
            exclusions = {}
            chosen = self.store.daily_candidates(self.cfg.engine, cutoff=999, planning_exclusions=exclusions)
        finally:
            self.store.connection.set_trace_callback(None)
        self.assertNotIn(run['job_id'], [j['id'] for j in chosen])
        self.assertEqual(exclusions['boss']['tailor_human_review'], 1)
        self.assertEqual(len([q for q in queries if 'json_each' in q]), 1)
        self.assertEqual(self.store.tailor_bound_ids(), {run['job_id']})
        self.assertTrue(self.store.tailor_bound(run['job_id']))
        self.assertFalse(self.store.tailor_bound(-1))

    def test_unapproved_missing_and_tampered_pdf_fail_closed(self):
        run = self.create(approve=False)
        with self.assertRaises(ValueError):
            self.preview(run)
        with TailorWorkflow(self.cfg) as flow:
            flow.approve(run['id'])
        path = Path(run['preview']['artifacts']['pdf'])
        path.write_bytes(b'tampered')
        with self.assertRaises(ValueError):
            self.preview(run)
        path.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.preview(run)
        self.assertEqual(self.store.connection.execute('SELECT count(*) FROM batches').fetchone()[0], 0)

    def test_confirm_revalidates_pdf_policy_and_truth(self):
        from job_agent.service.deliver import confirm
        for change in ('pdf', 'policy', 'truth'):
            with self.subTest(change=change):
                run = self.create(suffix=change)
                preview = self.preview(run)
                if change == 'pdf':
                    Path(run['preview']['artifacts']['pdf']).write_bytes(b'tampered')
                elif change == 'policy':
                    self.cfg.tailor.max_revisions += 1
                else:
                    (self.home/'master.md').write_text('# 合成档案\n更新后的真源。')
                with self.assertRaises(ValueError):
                    confirm(self.store, self.cfg, preview['batch_token'])
                self.assertEqual(self.store.get_batch(preview['batch_token'])['status'], 'pending')
                self.assertEqual(self.store.records(), [])

    def test_cooldown_and_history_block(self):
        run = self.create()
        other = self.store.upsert_job(platform='nowcoder', platform_job_id='prior', company='Synthetic 1', title='Other')
        from datetime import datetime, timedelta, timezone
        self.cfg.engine.cooldown.days = 1
        self.store.record_delivery(other, status='sent', created_at=(datetime.now(timezone.utc)-timedelta(days=20)).isoformat())
        with self.assertRaises(ValueError):
            self.preview(run)
        run = self.create(suffix='history')
        self.store.record_delivery(run['job_id'], status='unverified')
        with self.assertRaises(ValueError):
            self.preview(run)

    def test_none_greetings_and_configured_51job_attachment(self):
        from job_agent.service.deliver import confirm
        for platform in ('51job', 'nowcoder'):
            run = self.create(platform, suffix=platform)
            preview = self.preview(run)
            self.assertEqual(preview['jobs'][0]['greeting'], '')
            batch = self.store.get_batch(preview['batch_token'])
            self.assertEqual(batch['attachment_name'], 'synthetic.pdf' if platform == '51job' else '')
            confirm(self.store, self.cfg, preview['batch_token'])
            self.assertEqual(self.store.list_deliveries(run['job_id'])[-1]['greeting'], '')

    def test_multiple_runs_keep_per_job_greetings_and_salutation_with_utf16_cap(self):
        from job_agent.platforms.greeting import apply_hr_salutation, utf16_length
        from job_agent.service.deliver import confirm
        runs = [self.create(suffix=str(n)) for n in (1, 2)]
        for run in runs:
            self.store.connection.execute("UPDATE jobs SET hr_name='王女士',hr_title='总监' WHERE id=?", (run['job_id'],))
        preview = self.preview(*runs)
        for item in preview['jobs']:
            greeting = item['greeting']
            self.assertEqual(greeting.count('王总您好'), 1)
            self.assertEqual(apply_hr_salutation(greeting, '王女士', hr_title='总监', max_length=utf16_length(greeting)), greeting)
            self.assertLessEqual(utf16_length(greeting), 1000)
        confirm(self.store, self.cfg, preview['batch_token'])
        for item in preview['jobs']:
            self.assertEqual(self.store.list_deliveries(item['job_id'])[-1]['greeting'], item['greeting'])

    def test_utf16_over_cap_and_invalid_or_changed_job_rejected(self):
        from job_agent.service.tailor import delivery_item
        run = self.create()
        with TailorWorkflow(self.cfg) as flow:
            state = flow.approved_for_delivery(run['id'])
        self.cfg.engine.platforms['boss'].greeting_max_length = 20
        state['preview']['greeting'] = '我' + '😀'*12
        with self.assertRaises(ValueError):
            delivery_item(self.store, self.cfg, run['id'], state)
        for change in ("url='javascript:alert(1)'", "deleted_at='2026-12-01'"):
            self.store.connection.execute('UPDATE jobs SET '+change+' WHERE id=?', (run['job_id'],))
            with self.assertRaises(ValueError):
                self.preview(run)

    def test_confirm_exception_preserves_attempted_link_and_blocks_repreview(self):
        from job_agent.service.deliver import confirm
        run = self.create()
        preview = self.preview(run)
        with patch('job_agent.service.deliver._run_confirmed', side_effect=RuntimeError('synthetic stop')):
            with self.assertRaises(RuntimeError):
                confirm(self.store, self.cfg, preview['batch_token'])
        with TailorWorkflow(self.cfg) as flow:
            self.assertEqual(flow.delivery_link(run['id'])['status'], 'attempted')
        with self.assertRaises(ValueError):
            self.preview(run)

    def test_cli_preview_confirm_and_reject_preview_notify(self):
        from job_agent.cli import main
        run = self.create()
        args = ['tailor', 'deliver', '--database', str(self.store.path)]
        with patch('job_agent.config.load_config', return_value=self.cfg), patch('builtins.print') as output:
            self.assertEqual(main(args+['--id', run['id'], '--notify']), 1)
            self.assertEqual(main(args+['--id', run['id']]), 0)
            preview = json.loads(output.call_args.args[0])
            self.assertEqual(main(args+['--confirm', preview['batch_token']]), 0)

    def test_daily_does_not_take_confirmed_tailor_batch_even_without_tiering(self):
        run = self.create()
        preview = self.preview(run)
        self.store.confirm_batch(preview['batch_token'], config=self.cfg.engine.model_dump())
        chosen = self.store.daily_candidates(self.cfg.engine, cutoff=999)
        self.assertNotIn(run['job_id'], [j['id'] for j in chosen])

    def test_zhilian_tailored_message_uses_config_base_and_per_job_snapshot(self):
        from job_agent.service.deliver import confirm
        run = self.create('zhilian')
        preview = self.preview(run)
        batch = self.store.get_batch(preview['batch_token'])
        self.assertEqual(batch['greetings']['zhilian'], '默认正文')
        self.assertEqual(batch['attachment_name'], '')
        confirm(self.store, self.cfg, preview['batch_token'])
        self.assertEqual(self.store.list_deliveries(run['job_id'])[-1]['greeting'], preview['jobs'][0]['greeting'])

    def test_missing_pdf_export_and_resume_capability_hold(self):
        with patch('job_agent.tailor_graph.artifacts._export_pdf', return_value=None):
            run = self.create()
        with self.assertRaisesRegex(ValueError, 'verified_pdf_required'):
            self.preview(run)
        run = self.create('51job', suffix='no-attachment')
        self.cfg.engine.platforms['51job'].attachment_name = ''
        with self.assertRaisesRegex(ValueError, 'platform_not_deliverable'):
            self.preview(run)

    def test_notify_and_live_gates_preserve_pending_batch_without_effect(self):
        from job_agent.service.deliver import confirm
        run = self.create()
        token = self.preview(run)['batch_token']
        with self.assertRaisesRegex(ValueError, 'Dry-run cannot send'):
            confirm(self.store, self.cfg, token, notify=True)
        self.assertEqual(self.store.get_batch(token)['status'], 'pending')
        self.cfg.engine.dry_run = False
        with self.assertRaisesRegex(ValueError, '真实投递开关'):
            confirm(self.store, self.cfg, token)
        self.assertEqual(self.store.records(), [])
        with TailorWorkflow(self.cfg) as flow:
            self.assertEqual(flow.delivery_link(run['id'])['status'], 'pending')

    def test_duplicate_job_runs_and_unsupported_attachment_rejected(self):
        first = self.create()
        self.store.connection.execute("UPDATE jobs SET title='Synthetic changed role' WHERE id=?", (first['job_id'],))
        with TailorWorkflow(self.cfg, client=FakeLLM()) as flow:
            second = flow.approve(flow.run(self.store.get_job(first['job_id']), base_score=100)['id'])
        with self.assertRaisesRegex(ValueError, 'unique_jobs'):
            self.preview(first, second)
        self.cfg.engine.platforms['boss'].attachment_name = 'unsupported.pdf'
        with self.assertRaisesRegex(ValueError, 'attachment_unverified'):
            self.preview(second)
