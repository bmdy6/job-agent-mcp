"""Ordered fallback contracts, using synthetic providers and isolated ledgers only."""
import json
import os
import tempfile
import unittest
import yaml
from unittest.mock import Mock, patch

from pydantic import ValidationError
from job_agent.config import Settings
from job_agent.config.llm import ModelSettings, provider_settings, provider_settings_chain
from job_agent.service import llm_usage, model_requests, scoring


def chain_config():
    return Settings(scoring={'key_source': 'env', 'api_key_env': 'PRIMARY_TEST_KEY'},
        llm={'models': {
            'primary': {'model': 'local-model', 'base_url': 'http://localhost:9876/v1',
                        'service_tier': 'priority'},
            'secondary': {'model': 'deepseek-chat', 'base_url': 'https://api.deepseek.com',
                          'api_key_env': 'SECONDARY_TEST_KEY', 'require_ratelimit_header': False,
                          'pricing': {'input_per_million': 1, 'cached_input_per_million': 0,
                                      'output_per_million': 2, 'currency': 'USD'}}},
             **{p: {'model_ref': 'primary', 'fallback_model_refs': ['secondary']}
                for p in llm_usage.PURPOSES}})


def completion(data):
    return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(data)}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}


class FallbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {'JOB_AGENT_HOME': tmp.name,
                         'PRIMARY_TEST_KEY': 'synthetic-primary-secret',
                         'SECONDARY_TEST_KEY': 'synthetic-secondary-secret'})
        env.start()
        self.addCleanup(env.stop)
        self.config = chain_config()
        self.config.notify.draft_reply = True
        self.payload = {'model': 'old', 'service_tier': 'flex',
                        'messages': [{'role': 'user', 'content': 'private-prompt'}]}

    def test_config_overrides_validation_and_inheritance(self):
        fields = ('key_source', 'api_key_env', 'vault_path', 'vault_group', 'vault_service',
                  'vault_key', 'require_ratelimit_header')
        self.assertTrue(all(getattr(ModelSettings(), f) is None for f in fields))
        overrides = dict(key_source='vault', api_key_env='ANOTHER_KEY', vault_path='/tmp/synthetic',
                         vault_group='group', vault_service='service', vault_key='KEY',
                         require_ratelimit_header=False)
        self.config.llm.models['secondary'] = ModelSettings(model='vault-model', **overrides)
        settings = provider_settings_chain(self.config, 'scoring')[1][1]
        for name, value in overrides.items():
            self.assertEqual(getattr(settings, name), value)
        primary = provider_settings(self.config, 'scoring')
        self.assertEqual(primary.api_key_env, 'PRIMARY_TEST_KEY')
        self.assertTrue(primary.require_ratelimit_header)
        self.assertEqual(self.config.scoring.model, 'gpt-6.1-sol')
        for invalid in ({'api_key_env': 'bad-name'}, {'key_source': 'file'}):
            with self.assertRaises(ValidationError):
                ModelSettings(**invalid)
        Settings.model_validate(self.config.model_dump())
        for purpose in llm_usage.PURPOSES:
            data = self.config.model_dump()
            data['llm'][purpose]['fallback_model_refs'] = ['unknown']
            with self.subTest(purpose=purpose), self.assertRaisesRegex(ValueError, 'Unknown model_ref'):
                Settings.model_validate(data)

    def test_order_dedup_tiers_and_legacy_primary(self):
        self.config.llm.scoring.fallback_model_refs = ['primary', 'secondary', 'secondary', 'primary']
        chain = provider_settings_chain(self.config, 'scoring')
        self.assertEqual([m.model for m, _ in chain], ['local-model', 'deepseek-chat'])
        self.assertEqual([m.service_tier for m, _ in chain], ['priority', None])
        self.assertEqual([s.service_tier for _, s in chain], ['priority', None])
        self.config.llm.scoring.model_ref = None
        self.config.scoring.model_ref = 'primary'
        self.assertEqual(len(provider_settings_chain(self.config, 'scoring')), 2)
        self.config.scoring.model_ref = None
        self.assertEqual([m.model for m, _ in provider_settings_chain(self.config, 'scoring')],
                         ['gpt-6.1-sol', 'local-model', 'deepseek-chat'])

    def test_model_request_provider_and_network_fallback_records_actual_model(self):
        for exc in (model_requests.ProviderRejected('HTTP_429'),
                    model_requests.ProviderRejected('HTTP_503'),
                    ConnectionRefusedError('private-body'), OSError('private-body'),
                    TimeoutError('private-body')):
            with self.subTest(error=type(exc).__name__):
                transport = Mock(side_effect=[exc, (completion({'ok': True}), {})])
                req = model_requests.ModelRequest(self.config, 'scoring', 'test', transport=transport)
                req.reserve()
                original = dict(self.payload)
                with self.assertLogs(model_requests.__name__, level='WARNING') as logs:
                    req.complete(self.payload)
                self.assertEqual(self.payload, original)
                first, second = transport.call_args_list
                self.assertEqual(first.args[0]['service_tier'], 'priority')
                self.assertNotIn('service_tier', second.args[0])
                self.assertEqual(second.args[0]['model'], 'deepseek-chat')
                self.assertEqual(second.args[1].base_url, 'https://api.deepseek.com')
                self.assertEqual(second.args[2], 'synthetic-secondary-secret')
                self.assertEqual(req.model.model, 'deepseek-chat')
                self.assertFalse(req.settings.require_ratelimit_header)
                self.assertAlmostEqual(req.usage['cost'], .00014)
                with llm_usage.ledger() as db:
                    row = db.execute('SELECT model,status FROM calls WHERE id=?', (req.call_id,)).fetchone()
                self.assertEqual(tuple(row), ('deepseek-chat', 'completed'))
                for secret in ('synthetic-primary-secret', 'synthetic-secondary-secret', 'private-body', 'private-prompt'):
                    self.assertNotIn(secret, ' '.join(logs.output))
                with self.assertRaisesRegex(ValueError, 'already_dispatched'):
                    req.complete(self.payload)

    def test_three_model_chain_is_ordered_and_preserves_explicit_fallback_tier(self):
        self.config.llm.models['last'] = ModelSettings(model='last-model', service_tier='flex')
        self.config.llm.scoring.fallback_model_refs = ['secondary', 'secondary', 'last', 'primary']
        transport = Mock(side_effect=[model_requests.ProviderRejected('HTTP_429'),
                                     OSError('private-body'), ({}, {})])
        _, _, used = model_requests.dispatch_with_fallback(self.config, 'scoring', self.payload,
            transport=transport, credential_resolver=lambda settings: settings.api_key_env)
        self.assertEqual([call.args[0]['model'] for call in transport.call_args_list],
                         ['local-model', 'deepseek-chat', 'last-model'])
        self.assertEqual(transport.call_args.args[0]['service_tier'], 'flex')
        self.assertEqual(used.model, 'last-model')

    def test_reply_classification_uses_model_request_fallback(self):
        from job_agent.service import reply_classification
        result = {'category': 'question', 'confidence': .9, 'time_text': '', 'form': 'unknown'}
        with patch.object(reply_classification, 'request_completion', side_effect=[
                model_requests.ProviderRejected('HTTP_503'), (completion(result), {})]) as transport:
            out = reply_classification.classify('聊聊背景', self.config.scoring,
                                                 use_model=True, config=self.config)
        self.assertEqual(out['source'], 'model')
        self.assertEqual(transport.call_args.args[0]['model'], 'deepseek-chat')

    def test_missing_primary_credential_and_explicit_primary_overrides(self):
        resolver = Mock(side_effect=[ValueError('synthetic-primary-secret'), 'secondary-key'])
        transport = Mock(return_value=(completion({}), {}))
        req = model_requests.ModelRequest(self.config, 'scoring', 'test', transport=transport,
                                           credential_resolver=resolver)
        req.reserve()
        with self.assertLogs(model_requests.__name__, level='WARNING') as logs:
            req.complete(self.payload)
        self.assertNotIn('synthetic-primary-secret', ' '.join(logs.output))
        self.assertEqual(transport.call_args.args[2], 'secondary-key')
        self.assertEqual(req.served_model.model, 'deepseek-chat')
        primary, settings = provider_settings_chain(self.config, 'scoring')[0]
        primary = primary.model_copy(update={'model': 'snapshot-model', 'service_tier': 'default'})
        transport = Mock(side_effect=[model_requests.ProviderRejected('HTTP_503'), ({}, {})])
        resolver = Mock(return_value='fallback-key')
        model_requests.dispatch_with_fallback(self.config, 'scoring', self.payload,
            transport=transport, credential_resolver=resolver, primary_key='snapshot-key',
            primary_model=primary, primary_settings=settings)
        self.assertEqual(transport.call_args_list[0].args[0]['model'], 'snapshot-model')
        self.assertEqual(transport.call_args_list[0].args[2], 'snapshot-key')
        resolver.assert_called_once()

    def test_chain_exhaustion_preserves_last_exception_and_invalid_response_does_not_fallback(self):
        for last in (model_requests.ProviderRejected('HTTP_503'), OSError('last'), ValueError('last-key')):
            transport = Mock(side_effect=[model_requests.ProviderRejected('HTTP_429'), last])
            resolver = Mock(return_value='key')
            if isinstance(last, ValueError):
                resolver.side_effect = ['key', last]
            with self.subTest(last=last), self.assertRaises(type(last)) as caught:
                model_requests.dispatch_with_fallback(self.config, 'scoring', self.payload,
                    transport=transport, credential_resolver=resolver)
            self.assertIs(caught.exception, last)
        invalid = ValueError('invalid response')
        transport = Mock(side_effect=invalid)
        with self.assertRaises(ValueError) as caught:
            model_requests.dispatch_with_fallback(self.config, 'scoring', self.payload,
                transport=transport, credential_resolver=lambda _: 'key')
        self.assertIs(caught.exception, invalid)
        transport.assert_called_once()

    def test_untrusted_provider_exception_text_is_never_logged(self):
        transport = Mock(side_effect=[model_requests.ProviderRejected('HTTP_429 synthetic-primary-secret private-prompt'), ({}, {})])
        with self.assertLogs(model_requests.__name__, level='WARNING') as logs:
            model_requests.dispatch_with_fallback(self.config, 'scoring', self.payload,
                transport=transport, credential_resolver=lambda _: 'synthetic-secondary-secret')
        self.assertIn('provider_rejected', ' '.join(logs.output))
        for secret in ('synthetic-primary-secret', 'synthetic-secondary-secret', 'private-prompt'):
            self.assertNotIn(secret, ' '.join(logs.output))

    def test_draft_reply_and_followup_keep_scoring_monkeypatch_seams(self):
        from job_agent.service import draft_reply, followup
        from job_agent.store import Store
        text = '您好，想了解一下岗位目前的招聘进展，方便时期待您的回复。'
        for missing_key in (False, True):
            for purpose in ('draft_reply', 'followup'):
                with self.subTest(purpose=purpose, missing_key=missing_key):
                    transport = Mock(side_effect=[(completion({'text': text}), {})] if missing_key else
                                     [ConnectionRefusedError(), (completion({'text': text}), {})])
                    resolver = Mock(side_effect=[ValueError('missing'), 'secondary-key'] if missing_key else
                                    ['primary-key', 'secondary-key'])
                    with patch.object(scoring, 'request_completion', transport), patch.object(scoring, 'resolve_key', resolver):
                        if purpose == 'draft_reply':
                            with Store() as store, patch.object(draft_reply, 'load_answers', return_value={'到岗时间': '随时到岗'}):
                                result = draft_reply.suggest(store, {'id': str(missing_key), 'body': '什么时候到岗'}, self.config)
                            self.assertEqual(result['source'], 'generated')
                        else:
                            self.config.followup.generate.enabled = True
                            with patch.object(followup, 'valid_copy', return_value=True):
                                result, trace = followup.message({'original_greeting': '原始'}, self.config)
                            self.assertEqual(trace['source'], 'generated')
                    self.assertEqual(transport.call_args.args[0]['model'], 'deepseek-chat')
                    self.assertEqual(transport.call_args.args[2], 'secondary-key')

    def test_greeting_generation_dispatches_fallback(self):
        from job_agent.service import greeting_generation as greetings
        from job_agent.service.greeting_cache import GreetingCache
        self.config.greetings.generate.facts = ['做过项目']
        data = {'text': 'generated text', 'fact': '做过项目', 'experience': '经验', 'company_hook': '业务'}
        transport = Mock(side_effect=[model_requests.ProviderRejected('HTTP_503'), (completion(data), {})])
        with GreetingCache() as cache, patch.object(scoring, 'request_completion', transport), \
                patch.object(scoring, 'resolve_key', side_effect=['primary', 'secondary']), \
                patch.object(greetings, 'select_anecdote', return_value=None), \
                patch.object(greetings, 'validate_result', return_value='generated text'), \
                patch.object(greetings, '_lint', return_value={'ok': True, 'issues': []}):
            text, trace = greetings._generate({'platform': 'boss', 'platform_job_id': '1'}, self.config,
                                              cache, 'synthetic-cache', 'synthetic-run')
        self.assertEqual(trace['source'], 'generated')
        self.assertEqual(text, 'generated text')
        self.assertEqual(transport.call_args.args[0]['model'], 'deepseek-chat')

    def test_scoring_preflight_and_health_accept_secondary_key(self):
        for check in (lambda: scoring.check_credentials(self.config), lambda: scoring.setup_checks()):
            with patch.object(scoring, 'load_config', return_value=self.config), \
                    patch.object(scoring, 'materials', return_value={}), \
                    patch.object(scoring, 'resolve_key', side_effect=[ValueError('primary missing'), 'secondary-key']):
                result = check()
            if result is not None:
                self.assertTrue(result['scoring_credentials']['ok'])
        primary = ValueError('primary missing')
        with patch.object(scoring, 'resolve_key', side_effect=[primary, ValueError('secondary missing')]):
            with self.assertRaises(ValueError) as caught:
                scoring.check_credentials(self.config)
        self.assertIs(caught.exception, primary)


class ScoringFallbackIntegrationTests(unittest.TestCase):
    from tests import test_scoring as fixtures
    setUp = fixtures.ScoringTest.setUp
    start = fixtures.ScoringTest.start

    def test_start_worker_and_score_use_secondary_when_primary_key_missing(self):
        from job_agent.store import Store
        config = chain_config()
        config.scoring.resume_path = str(self.home / 'resume.md')
        (self.home / 'config.yaml').write_text(yaml.safe_dump(config.model_dump(exclude_unset=True)))
        def key(settings):
            if settings.model == 'local-model':
                raise ValueError('primary missing')
            return 'secondary-key'
        with patch.object(scoring, 'resolve_key', side_effect=key), \
                patch.object(scoring, 'request_completion', return_value=(self.fixtures.response(), {})) as transport:
            self.assertTrue(scoring.setup_checks()['scoring_credentials']['ok'])
            run = self.start()
            scoring.execute_run(run)
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(transport.call_args.args[0]['model'], 'deepseek-chat')
        self.assertEqual(transport.call_args.args[2], 'secondary-key')
        with Store() as store:
            row = store.connection.execute('SELECT score,model FROM job_scores WHERE job_id=?', (self.a,)).fetchone()
            self.assertEqual(tuple(row), (82, 'deepseek-chat'))
