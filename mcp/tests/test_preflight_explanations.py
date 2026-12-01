import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.platforms.zhilian import default_greeting as site
from job_agent.store import SQLiteDeliveryStore


class DefaultGreetingPreflightTests(unittest.TestCase):
    def page(self, text, matches=0, selected=False):
        page = Mock()
        rows = [{'id': 1, 'text': text if selected else '旧文案', 'selected': True}]
        rows += [{'id': i + 2, 'text': text, 'selected': False} for i in range(matches)]
        page.evaluate.return_value = {'ready': True, 'origin': 'https://i.zhaopin.com',
            'path': '/im/greeting/setting', 'rows': rows}
        return page

    def test_readonly_distinguishes_create_reuse_unchanged_and_blocks_without_writing(self):
        cases = [('甲' * 200, 0, False, 'create', True, ''),
                 ('甲' * 201, 0, False, 'blocked', False, 'editor_length_exceeded'),
                 ('甲' * 201, 1, False, 'reuse', True, ''),
                 ('甲' * 201, 0, True, 'unchanged', True, ''),
                 ('甲', 2, False, 'blocked', False, 'ambiguous_match'),
                 ('甲', 1, True, 'blocked', False, 'ambiguous_match'),
                 (' ', 0, False, 'blocked', False, 'empty_greeting'),
                 ('😀' * 100, 0, False, 'create', True, ''),
                 ('😀' * 100 + '甲', 0, False, 'blocked', False, 'editor_length_exceeded')]
        for text, count, selected, plan, executable, reason in cases:
            with self.subTest(plan=plan, units=len(text.encode('utf-16-le')) // 2, count=count):
                page = self.page(text, count, selected)
                result = site.synchronize(page, text, False)
                self.assertEqual((result['plan'], result['executable'], result['reason']),
                                 (plan, executable, reason))
                self.assertEqual(result['desired'], text)
                self.assertEqual(result['different'], not selected)
                self.assertEqual(result['verified'], selected)
                self.assertFalse(result['changed'])
                page.click.assert_not_called()
                page.fill.assert_not_called()
                page.goto.assert_not_called()

    def test_confirm_rechecks_blocked_new_or_ambiguous_text_before_writes(self):
        for text, count, selected in [('甲' * 201, 0, False), ('甲', 2, False), ('甲', 1, True)]:
            page = self.page(text, count, selected)
            with self.assertRaises(ValueError):
                site.synchronize(page, text, True)
            page.click.assert_not_called()
            page.fill.assert_not_called()

    def test_confirm_reuses_existing_over_200_units_without_creating_or_truncating(self):
        text = '甲' * 201
        page = self.page(text, 1)
        before = page.evaluate.return_value
        after = {**before, 'rows': [{'id': 2, 'text': text, 'selected': True}]}
        page.evaluate.side_effect = [before, {'state': 'accepted'}, after]
        result = site.synchronize(page, text, True)
        self.assertEqual(result['plan'], 'reuse')
        self.assertEqual(result['desired'], text)
        self.assertTrue(result['verified'])
        page.fill.assert_not_called()
        page.click.assert_any_call('#greeting-item-2 .greeting-list__default')
        self.assertNotIn(((site.ADD,), {}), page.click.call_args_list)


class DeliveryNoticeTests(unittest.TestCase):
    def test_docx_attachment_notice_preserves_name_without_claiming_pdf(self):
        from job_agent.service.mcp_backend import preview
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home, JOB_AGENT_TESTING='1'):
            name = '候选人_完整简历.docx'
            cfg = Settings(engine={'platforms': {'51job': {'enabled': True,
                'attachment_name': name, 'greeting_mode': 'none', 'greeting_max_length': 301}}})
            with SQLiteDeliveryStore(dry_run=False) as db:
                ident = str(db.upsert_job(platform='51job', platform_job_id='docx', url='https://example.invalid/docx'))
            with patch('job_agent.service.mcp_backend.load_config', return_value=cfg):
                result = preview([ident])
            item = result['items'][0]
            self.assertEqual(item['attachment_name'], name)
            self.assertIn(name, item['delivery_notice'])
            self.assertEqual(item['delivery_notice'], result['batch']['delivery_notices']['51job'])
            self.assertNotIn('PDF', item['delivery_notice'].upper())

    def test_mcp_and_underlying_preview_disclose_application_before_exact_attachment(self):
        from job_agent.service.mcp_backend import preview
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home, JOB_AGENT_TESTING='1'):
            cfg = Settings(engine={'platforms': {
                '51job': {'enabled': True, 'attachment_name': '候选人_完整简历.pdf', 'greeting_mode': 'none', 'greeting_max_length': 301},
                'boss': {'enabled': True, 'greeting': '完整文案', 'greeting_max_length': 1000}}})
            with SQLiteDeliveryStore(dry_run=False) as db:
                ids = [str(db.upsert_job(platform=p, platform_job_id=p,
                    url='https://example.invalid/' + p)) for p in ('51job', 'boss')]
            with patch('job_agent.service.mcp_backend.load_config', return_value=cfg), \
                 patch('job_agent.browser.ego.EgoBrowser', side_effect=AssertionError('preview must be offline')), \
                 patch('job_agent.service.tasks.start') as start:
                result = preview(ids)
            start.assert_not_called()
            notice = result['batch']['delivery_notices']['51job']
            self.assertEqual(result['items'][0]['delivery_notice'], notice)
            self.assertIsNone(result['items'][1]['delivery_notice'])
            for expected in ('候选人_完整简历.pdf', '在线简历申请', '首', '尚不保证', '成功回执', '不重投'):
                self.assertIn(expected, notice)
            self.assertIn('delivery_notice', result['instruction'])
            self.assertEqual(result['items'][0]['attachment_name'], '候选人_完整简历.pdf')
            with SQLiteDeliveryStore(dry_run=False) as db:
                self.assertEqual(db.get_batch(result['confirm_token'])['status'], 'pending')
                self.assertEqual(db.records(), [])

    def test_51job_missing_attachment_remains_held_and_explained(self):
        from job_agent.service.deliver import preview
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home, JOB_AGENT_TESTING='1'):
            cfg = Settings(engine={'dry_run': False, 'platforms': {'51job': {'enabled': True, 'greeting_max_length': 301}}})
            with SQLiteDeliveryStore(dry_run=False) as db:
                jid = db.upsert_job(platform='51job', platform_job_id='one', url='https://example.invalid/one')
                result = json.loads(preview(db, cfg, job_ids=[jid]))
            self.assertEqual(result['delivery_holds']['51job']['resume_block'], 'resume_attachment_required')
            self.assertIn('未配置', result['delivery_notices']['51job'])
