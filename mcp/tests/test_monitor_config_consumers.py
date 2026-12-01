"""Monitor config regressions with synthetic data and fake transports only."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import yaml
from job_agent.config import load_config
from job_agent.config.llm import resolve_model
from job_agent.monitor.config import load_settings
from job_agent.service import draft_reply, reply_classification, llm_usage
from job_agent.service.prompt_files import render_prompt
from job_agent.store import Store


class MonitorConfigConsumerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name)
        env.start(); self.addCleanup(env.stop)
        self.store = Store()
        self.addCleanup(self.store.close)
        self.data = {
            'llm': {'models': {'fixture': {'model': 'synthetic-model', 'base_url': 'https://example.invalid/v1'}},
                    'reply_classification': {'model_ref': 'fixture'}, 'draft_reply': {'model_ref': 'fixture'}},
            'profile': {'name': '候选人', 'role': '测试开发', 'availability': '稍后协商'},
            'prompts': {p: '$JOB_AGENT_HOME/'+p+'.md' for p in ('reply_classification', 'draft_reply')},
            'qa': {'path': '$JOB_AGENT_HOME/answers.yaml'},
            'greetings': {'generate': {'facts': ['做过合成数据测试。']}},
            'notify': {'draft_reply': True},
            'engine': {'timezone': 'UTC', 'platforms': {'boss': {'expected_account_type': 'professional'}},
                       'monitor': {'classification_model_enabled': True, 'classification_model_limit': 1}}}
        (self.home/'answers.yaml').write_text('到岗时间: 稍后协商。\n')
        for p in ('reply_classification', 'draft_reply'):
            (self.home/(p+'.md')).write_text(p+'|{role}|{availability}')
        self.save()

    def save(self):
        (self.home/'config.yaml').write_text(yaml.safe_dump(self.data, allow_unicode=True))

    def test_zero_global_budget_blocks_both_consumers_before_transport(self):
        self.data['llm']['budget'] = {'daily_calls': 0}; self.save()
        for ident, loader in enumerate((load_config, lambda: load_settings()[0]), 10):
            with self.subTest(loader=loader.__name__), \
                 patch('job_agent.service.reply_classification.request_completion') as classify_api, \
                 patch('job_agent.service.scoring.request_completion') as draft_api, \
                 patch('job_agent.service.scoring.resolve_key', return_value='fixture'), \
                 patch('job_agent.notify.send_one') as notify:
                cfg = loader()
                out = reply_classification.classify('聊聊背景', cfg.scoring, use_model=True, config=cfg)
                self.assertEqual(out['error'], 'daily_budget_exhausted')
                draft = draft_reply.suggest(self.store, {'id': ident, 'body': '到岗时间？'}, cfg)
                self.assertEqual(draft['source'], 'standard')
                classify_api.assert_not_called(); draft_api.assert_not_called(); notify.assert_not_called()
                with llm_usage.ledger() as db:
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM calls').fetchone()[0], 0)

    def test_models_prompts_profile_qa_and_account_constraint_reach_consumers(self):
        full, monitor = load_config(), load_settings()[0]
        for field in ('llm', 'profile', 'prompts', 'qa', 'greetings'):
            self.assertEqual(getattr(full, field), getattr(monitor, field))
        for purpose in ('reply_classification', 'draft_reply'):
            self.assertEqual(resolve_model(full, purpose), resolve_model(monitor, purpose))
            self.assertEqual(render_prompt(purpose, monitor), purpose+'|测试开发|稍后协商')
        from job_agent.service.safety import PlatformSafety
        from job_agent.browser.base import FakeBrowser
        from types import SimpleNamespace
        with patch('job_agent.observability.recover_alerts'), patch('job_agent.notify.send_one') as notify:
            for cfg in (full, monitor):
                check = unittest.mock.Mock(return_value=SimpleNamespace(ok=True, reason='ok'))
                PlatformSafety(FakeBrowser(), self.store, cfg, check=check).inspect('boss')
                self.assertEqual(check.call_args.kwargs['expected_account_type'], 'professional')
            notify.assert_not_called()
        response = {'choices': [{'message': {'content': json.dumps({'text': '稍后协商。'})}}]}
        with patch('job_agent.service.scoring.resolve_key', return_value='fixture'), \
             patch('job_agent.service.scoring.request_completion', return_value=(response, {})) as api:
            out = draft_reply.suggest(self.store, {'id': 2, 'body': '到岗时间？'}, monitor)
        self.assertEqual(out['source'], 'generated')
        payload, provider, _ = api.call_args.args
        self.assertEqual(payload['model'], 'synthetic-model')
        self.assertEqual(provider.base_url, 'https://example.invalid/v1')
        material = json.loads(payload['messages'][1]['content'])
        self.assertEqual(material['standard_answers'], {'到岗时间': '稍后协商。'})
        self.assertEqual(material['profile']['role'], '测试开发')
        self.assertIn('做过合成数据测试。', material['experience'])

    def test_daily_extension_precedence_and_unconsumed_compatibility(self):
        (self.home/'daily.yaml').write_text('daily: {enabled: true}\nengine: {cooldown: {days: 4}}\ncollect: {refresh_daily: true}\n')
        self.data['engine']['cooldown'] = {'days': 8}; self.save()
        full, monitor = load_config(), load_settings()[0]
        from job_agent.config import load_config_data
        effective = load_config_data()
        self.assertEqual(effective['engine']['cooldown']['days'], 8)
        self.assertTrue(effective['collect']['refresh_daily'])
        self.assertTrue(effective['daily']['enabled'])
        self.assertEqual(full.engine.cooldown.days, 8)
        self.assertEqual(full.engine.timezone, monitor.engine.timezone)
        self.assertEqual(full.llm, monitor.llm)
        self.data['collect'] = {'future_collection_option': True}
        self.data['engine']['future_delivery_option'] = True
        self.data['engine']['platforms']['boss']['future_delivery_option'] = True
        self.data['engine']['platforms']['boss']['expected_account_type_override'] = 'student'
        self.save()
        self.assertEqual(load_settings()[0].llm, monitor.llm)
        self.assertIn('future_collection_option', (self.home/'config.yaml').read_text())
        (self.home/'daily.yaml').write_text('llm: {budget: {daily_calls: 10}}\n')
        for loader in (load_config, load_settings):
            with self.assertRaisesRegex(ValueError, 'daily.yaml accepts only'):
                loader()

    def test_consumed_errors_fail_and_old_defaults_match(self):
        cases = [('llm', {'budget': {'daily_call': 0}}), ('profile', {'rol': 'fixture'}),
                 ('qa', {'path': []}), ('prompts', {'draft_repy': 'fixture'}),
                 ('engine', {'platforms': {'boss': {'expected_account_type': 'invalid'}}}),
                 ('engine', {'platforms': {'boss': []}})]
        for section, value in cases:
            with self.subTest(section=section, value=value):
                (self.home/'config.yaml').write_text(yaml.safe_dump({section: value}))
                with self.assertRaises(ValueError): load_settings()
        for legacy in ({}, {'scoring': {'model': 'legacy-model'}}):
            (self.home/'config.yaml').write_text(yaml.safe_dump(legacy))
            full, monitor = load_config(), load_settings()[0]
            for purpose in ('reply_classification', 'draft_reply'):
                self.assertEqual(resolve_model(full, purpose), resolve_model(monitor, purpose))

    def test_shared_identity_and_timezone_typos_fail_before_defaults(self):
        for section, expected in (
            ({'platforms': {'boss': {'expected_account_typ': 'professional'}}}, 'expected_account_type'),
            ({'timezon': 'UTC'}, 'timezone'),
        ):
            with self.subTest(section=section):
                (self.home/'config.yaml').write_text(yaml.safe_dump({'engine': section}))
                with self.assertRaisesRegex(ValueError, expected):
                    load_settings()

    def test_unused_daily_extension_cannot_block_monitor(self):
        self.data['collect'] = False
        self.save()
        for extension in (
            'collect: {refresh_daily: true}\n',
            'daily: {enabled: true}\n'
            'engine: {cooldown: {days: 4}, future_delivery_option: true}\n'
            'future_daily_section: {enabled: true}\n',
        ):
            with self.subTest(extension=extension):
                (self.home/'daily.yaml').write_text(extension)
                cfg, _ = load_settings()
                self.assertEqual(cfg.engine.platforms['boss'].expected_account_type, 'professional')
                self.assertEqual(cfg.engine.timezone, 'UTC')

    def test_classification_cap_claim_before_network_and_unknown_no_replay(self):
        cfg = load_settings()[0]
        job = self.store.upsert_job(platform='boss', platform_job_id='synthetic')
        ids = [self.store.add_reply(job, message_id=str(i), direction='inbound',
               body='聊聊背景', id_origin='platform') for i in range(2)]
        def transport(payload, provider, credential):
            self.assertEqual(payload['model'], 'synthetic-model')
            self.assertEqual(provider.base_url, 'https://example.invalid/v1')
            self.assertEqual(payload['messages'][0]['content'], 'reply_classification|测试开发|稍后协商')
            state = self.store.connection.execute(
                'SELECT classification_source FROM replies WHERE id=?', (ids[0],)).fetchone()[0]
            self.assertEqual(state, 'processing')
            with llm_usage.ledger() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calls WHERE status='in_progress'").fetchone()[0], 1)
            raise TimeoutError('synthetic unknown outcome')
        with patch('job_agent.service.reply_classification.resolve_key', return_value='fixture'), \
             patch('job_agent.service.reply_classification.request_completion', side_effect=transport) as api, \
             patch('job_agent.notify.send_one') as notify:
            result = reply_classification.classify_pending(self.store, cfg)
            self.assertEqual(result, {'classified': 2, 'model_calls': 1})
            self.assertEqual(reply_classification.classify_pending(self.store, load_settings()[0])['classified'], 0)
            api.assert_called_once(); notify.assert_not_called()
        with llm_usage.ledger() as db:
            self.assertEqual(db.execute('SELECT status FROM calls').fetchone()[0], 'provider_error')
