"""Synthetic, offline coverage of greeting selection and account-default drift."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.platforms.zhilian.apply import ZhilianAdapter
from job_agent.platforms.zhilian import default_greeting as site
from job_agent.service.deliver import preview, confirm
from job_agent.service.greeting_generation import generate
from job_agent.store import SQLiteDeliveryStore


def config(default='长' * 240, short='简短问候'):
    return Settings(engine={'default_greeting': default, 'short_greeting': short,
        'platforms': {p: {'enabled': True, 'greeting_max_length': cap,
            'greeting_mode': mode, 'interval_seconds': 0}
            for p, cap, mode in [('boss', 1000, 'send_message'),
                                 ('zhilian', 200, 'platform_default')]}})


def page_with(current, *others):
    page = Mock()
    page.evaluate.return_value = {'ready': True, 'origin': 'https://i.zhaopin.com',
        'path': '/im/greeting/setting', 'rows': [
            {'id': i + 1, 'text': text, 'selected': i == 0}
            for i, text in enumerate((current, *others))]}
    return page


class GreetingConsistencyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=temp.name, JOB_AGENT_TESTING='1')
        env.start()
        self.addCleanup(env.stop)

    def test_utf16_fallback_and_roundtrip(self):
        cfg = config(default='😀' * 101)
        self.assertEqual(cfg.engine.platforms['zhilian'].greeting, '简短问候')
        restored = Settings.model_validate(cfg.model_dump())
        restored.engine.dry_run = False
        for c in (cfg, restored):
            meta = c.engine.greeting_selection('zhilian')
            self.assertEqual(meta['selected_variant'], 'short')
            self.assertEqual(meta['fallback_reason'], 'default_exceeds_platform_cap')
            self.assertEqual(meta['platform_cap'], 200)

    def test_default_exact_boundary_override_and_none(self):
        cfg = config(default='😀' * 100)
        self.assertEqual(cfg.engine.greeting_selection('zhilian')['selected_variant'], 'default')
        self.assertEqual(cfg.engine.greeting_selection('zhilian')['fallback_reason'], '')
        cfg.engine.platforms['zhilian'].greeting = '平台覆盖'
        self.assertEqual(cfg.engine.greeting_selection('zhilian')['selected_variant'], 'default')
        cfg.engine.platforms['zhilian'].greeting_mode = 'none'
        self.assertEqual(cfg.engine.greeting_selection('zhilian')['greeting_mode'], 'none')

    def test_config_rejects_oversized_cap_or_text_without_truncating(self):
        for options in ({'greeting_max_length': 201},
                        {'greeting_max_length': 200, 'greeting': '😀' * 101}):
            with self.subTest(options=list(options)), self.assertRaises(ValueError):
                Settings(engine={'platforms': {'zhilian': options}})

    def test_adapter_rejects_oversized_even_with_legacy_cap_before_read_or_click(self):
        for cap in (200, 500):
            adapter = ZhilianAdapter(Mock(), SimpleNamespace(greeting_max_length=cap))
            adapter.page = Mock()
            with self.assertRaisesRegex(ValueError, '200|超长'):
                adapter.send_greeting('😀' * 100 + '甲')
            adapter.page.assert_not_called()
            adapter.page.evaluate.assert_not_called()
            adapter.page.click.assert_not_called()
            self.assertFalse(adapter.attempted)

    def test_adapter_accepts_exact_boundary_and_respects_lower_configured_cap(self):
        text = '😀' * 100
        adapter = ZhilianAdapter(Mock(), {'greeting_max_length': 200})
        adapter.page, adapter.space, adapter.identity = Mock(), Mock(), {'id': 'synthetic'}
        adapter.space.tabs.return_value = []
        with patch.object(adapter, 'check_applied', return_value=False):
            adapter.send_greeting(text)
        self.assertEqual(adapter.greeting, text)
        self.assertTrue(adapter.attempted)
        adapter.page.click.assert_called_once()
        smaller = ZhilianAdapter(Mock(), {'greeting_max_length': 10})
        with self.assertRaises(ValueError):
            smaller.send_greeting('😀' * 6)

    def test_generation_trace_discloses_fixed_modes_without_llm_or_site_sync(self):
        cfg = config()
        for enabled in (False, True):
            cfg.greetings.generate.enabled = enabled
            with patch('job_agent.service.scoring.request_completion') as request:
                text, trace = generate({'platform': 'zhilian'}, cfg)
            self.assertEqual(text, '简短问候')
            self.assertEqual(trace['selected_variant'], 'short')
            self.assertEqual(trace['greeting_mode'], 'platform_default')
            self.assertEqual(trace['platform_cap'], 200)
            self.assertEqual(trace['fallback_reason'], 'default_exceeds_platform_cap')
            self.assertEqual(trace['greeting_text_role'], 'expected_site_default')
            self.assertFalse(trace['site_default_verified'])
            request.assert_not_called()

    def test_preview_delivery_snapshot_and_readonly_status_preserve_metadata(self):
        from job_agent.service.read_tools import jobs_from
        cfg = config()
        with SQLiteDeliveryStore(self.home / 'dry.sqlite3') as store:
            ids = [store.upsert_job(platform=p, platform_job_id=p, url='https://example.invalid/' + p)
                   for p in ('boss', 'zhilian')]
            with patch('job_agent.platforms.zhilian.default_greeting.synchronize') as sync:
                batch = json.loads(preview(store, cfg, job_ids=ids))
                meta = batch['greeting_metadata']['zhilian:zhilian']
                self.assertEqual(meta['selected_variant'], 'short')
                self.assertFalse(meta['site_default_verified'])
                self.assertEqual(batch['greeting_metadata']['boss:boss']['selected_variant'], 'default')
                self.assertIn('由站点账户默认招呼语发送（需与本地短文案保持同步）', batch['delivery_notices']['zhilian'])
                text = confirm(store, cfg, batch['token'])
                sync.assert_not_called()
            self.assertIn('由站点账户默认招呼语发送', text)
            stored = store.get_batch(batch['token'])['greetings']['_generation']['zhilian:zhilian']
            self.assertEqual(stored['fallback_reason'], 'default_exceeds_platform_cap')
            job = next(j for j in jobs_from(store) if j['platform'] == 'zhilian')
            self.assertEqual(job['greeting_metadata'], meta)

    def test_whitespace_only_differences_do_not_write(self):
        page = page_with(' 简短\r\n问候\u00a0😀 ')
        result = site.synchronize(page, '简短\n\n问候 😀', confirm=True)
        self.assertFalse(result['different'])
        self.assertTrue(result['verified'])
        self.assertEqual(result['comparison']['status'], 'match')
        page.click.assert_not_called()
        page.fill.assert_not_called()

    def test_normalized_duplicates_block_reuse(self):
        page = page_with('旧文案', '简短\n问候', '简短 问候')
        result = site.synchronize(page, '简短问候')
        self.assertEqual(result['reason'], 'ambiguous_match')
        with self.assertRaises(ValueError):
            site.synchronize(page, '简短问候', True)
        page.click.assert_not_called()

    def test_mcp_preview_exposes_expected_copy_metadata(self):
        from job_agent.service.mcp_backend import preview as mcp_preview
        cfg = config()
        with SQLiteDeliveryStore(dry_run=False) as store:
            ident = str(store.upsert_job(platform='zhilian', platform_job_id='mcp',
                                        url='https://example.invalid/mcp'))
        with patch('job_agent.service.mcp_backend.load_config', return_value=cfg):
            item = mcp_preview([ident])['items'][0]
        self.assertEqual(item['greeting_metadata']['greeting_mode'], 'platform_default')
        self.assertEqual(item['generation']['selected_variant'], 'short')
        self.assertIn('未核验', item['delivery_notice'])

    def test_daily_summary_warns_without_disclosing_body(self):
        from job_agent.service.daily import delivery_message
        with patch('job_agent.service.daily.load_config', return_value=config()):
            _, text = delivery_message({'delivery': {'zhilian': {'sent': 1}},
                                       'today_success': {}, 'next_resume_at': None})
        self.assertIn('由站点账户默认招呼语发送', text)
        self.assertNotIn('简短问候', text)

    def test_legacy_batch_status_does_not_invent_metadata(self):
        from job_agent.engine.models import Job, Status, Reason
        from job_agent.service.read_tools import jobs_from
        cfg = config()
        job = Job('zhilian', 'old', 'https://example.invalid/old')
        with SQLiteDeliveryStore(self.home / 'legacy.sqlite3') as store:
            token = store.create_batch([job], {'zhilian': '历史期望值'}, '', cfg.engine.model_dump())
            store.confirm_batch(token, config=cfg.engine.model_dump())
            store.update(job, Status.SENT, Reason.APPLICATION_CONFIRMED)
            self.assertNotIn('greeting_metadata', jobs_from(store)[0])

    def test_drift_details_are_text_free_and_count_utf16(self):
        page = page_with('站点旧文案😀')
        result = site.synchronize(page, '本地新文案😀')
        comparison = result['comparison']
        self.assertEqual(comparison['status'], 'drift')
        self.assertEqual(comparison['platform_cap'], 200)
        self.assertEqual(comparison['current_utf16_units'], 7)
        self.assertEqual(comparison['desired_utf16_units'], 7)
        encoded = json.dumps(comparison, ensure_ascii=False)
        self.assertNotIn('站点旧文案', encoded)
        self.assertNotIn('本地新文案', encoded)
        page.click.assert_not_called()
        page.fill.assert_not_called()

    def test_sync_blocks_oversized_existing_or_selected_text(self):
        text = '😀' * 101
        for current, others in [(text, ()), ('旧文案', (text,))]:
            page = page_with(current, *others)
            result = site.synchronize(page, text)
            self.assertEqual(result['plan'], 'blocked')
            self.assertEqual(result['reason'], 'editor_length_exceeded')
            self.assertEqual(result['comparison']['status'], 'invalid_desired')
            with self.assertRaisesRegex(ValueError, '200 UTF-16'):
                site.synchronize(page, text, True)
            page.click.assert_not_called()
            page.fill.assert_not_called()

    def test_whitespace_counts_towards_limit_and_not_truncated(self):
        text = '甲' + ' ' * 200
        result = site.synchronize(page_with('甲'), text)
        self.assertEqual(result['plan'], 'blocked')
        self.assertEqual(result['comparison']['desired_utf16_units'], 201)
        self.assertEqual(result['desired'], text)
