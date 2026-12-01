"""Shared request contracts with durable SQLite claims and synthetic transports."""
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.service import llm_usage, model_requests


class ModelRequestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name, FIXTURE_MODEL_KEY='synthetic')
        env.start()
        self.addCleanup(env.stop)
        self.config = Settings(scoring={'key_source': 'env', 'api_key_env': 'FIXTURE_MODEL_KEY'},
            llm={'models': {'fixture': {'model': 'fixture-model', 'pricing': {
                'input_per_million': 10, 'cached_input_per_million': 2,
                'output_per_million': 30, 'currency': 'TEST'}}},
                **{p: {'model_ref': 'fixture'} for p in llm_usage.PURPOSES}})
        self.payload = {'messages': [{'role': 'user', 'content': 'synthetic'}]}

    def request(self, purpose, transport, **kwargs):
        return model_requests.ModelRequest(self.config, purpose, 'synthetic-run',
                                          transport=transport, **kwargs)

    def test_each_purpose_success_claims_before_network_and_accounts_once(self):
        for purpose in llm_usage.PURPOSES:
            with self.subTest(purpose=purpose):
                def fake(payload, settings, key):
                    with llm_usage.ledger() as db:
                        row = db.execute('SELECT * FROM calls WHERE id=?', (request.call_id,)).fetchone()
                    self.assertEqual(row['status'], 'dispatched')
                    self.assertEqual(row['purpose'], purpose)
                    self.assertEqual(settings.model, 'fixture-model')
                    self.assertEqual(key, 'synthetic')
                    return {'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}, {}
                fake = Mock(side_effect=fake)
                request = self.request(purpose, fake)
                self.assertTrue(request.reserve()[0])
                request.complete(self.payload)
                self.assertAlmostEqual(request.usage['cost'], .0016)
                self.assertEqual(request.usage['currency'], 'TEST')
                with self.assertRaisesRegex(ValueError, 'already_dispatched'):
                    request.complete(self.payload)
                fake.assert_called_once()

    def test_each_purpose_denied_reservation_never_calls_transport(self):
        self.config.llm.budget.daily_calls = 0
        for purpose in llm_usage.PURPOSES:
            with self.subTest(purpose=purpose):
                fake = Mock()
                request = self.request(purpose, fake)
                self.assertEqual(request.reserve(), (None, 'daily_budget_exhausted'))
                with self.assertRaisesRegex(ValueError, 'not_reserved'):
                    request.complete(self.payload)
                fake.assert_not_called()

    def test_each_purpose_interrupt_is_charged_as_unknown_and_not_replayed(self):
        for purpose in llm_usage.PURPOSES:
            with self.subTest(purpose=purpose):
                fake = Mock(side_effect=KeyboardInterrupt())
                request = self.request(purpose, fake)
                request.reserve()
                with self.assertRaises(KeyboardInterrupt):
                    request.complete(self.payload)
                self.assertIsNone(request.usage['cost'])
                with self.assertRaisesRegex(ValueError, 'already_dispatched'):
                    request.complete(self.payload)
                fake.assert_called_once()

    def test_reconstructed_identity_cannot_replay_or_cross_purpose(self):
        first = self.request('scoring', Mock(side_effect=TimeoutError('private text')))
        first.reserve()
        with self.assertRaises(model_requests.ProviderUnknown) as caught:
            first.complete(self.payload)
        self.assertNotIn('private', str(caught.exception))
        fake = Mock()
        for purpose in ('scoring', 'greetings'):
            second = self.request(purpose, fake, call_id=first.call_id)
            with self.assertRaisesRegex(ValueError, 'already_dispatched'):
                second.complete(self.payload)
        fake.assert_not_called()

    def test_price_snapshot_and_inflight_money_blocking(self):
        def fake(*_):
            other = self.request('greetings', Mock())
            self.assertEqual(other.reserve()[1], 'budget_call_in_progress')
            return {'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}, {}
        self.config.llm.budget.daily_cost = 100
        request = self.request('scoring', fake)
        request.reserve()
        self.config.llm.models['fixture'].pricing.input_per_million = 999
        request.complete(self.payload)
        self.assertAlmostEqual(request.usage['cost'], .0016)

    def test_http_permissions_are_safe_and_have_unknown_cost(self):
        fake = Mock(side_effect=model_requests.ProviderRejected('HTTP_403'))
        request = self.request('scoring', fake)
        request.reserve()
        with self.assertRaisesRegex(model_requests.ProviderRejected, '^HTTP_403$'):
            request.complete(self.payload)
        self.assertIsNone(request.usage['cost'])
        fake.assert_called_once()

    def test_classification_success_and_budget_fallback(self):
        from job_agent.service.reply_classification import classify
        reply = {'category': 'question', 'confidence': .9, 'time_text': '', 'form': 'unknown'}
        response = {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(reply)}}]}
        with patch('job_agent.service.reply_classification.request_completion', return_value=(response, {})) as fake:
            out = classify('聊聊背景', self.config.scoring, use_model=True, config=self.config)
            self.assertEqual((out['category'], out['source']), ('question', 'model'))
            self.config.llm.reply_classification.daily_calls = 1
            out = classify('聊聊背景', self.config.scoring, use_model=True, config=self.config)
            self.assertEqual(out['error'], 'daily_budget_exhausted')
            fake.assert_called_once()

    def test_default_transport_uses_the_same_claim_and_accounting_path(self):
        with patch.object(model_requests, 'HTTPSConnection') as factory:
            http = factory.return_value.getresponse.return_value
            http.status = 200
            http.getheaders.return_value = []
            http.read.return_value = b'{"usage":{"prompt_tokens":100,"completion_tokens":20}}'
            request = model_requests.ModelRequest(self.config, 'scoring', 'synthetic-run')
            request.reserve()
            request.complete(self.payload)
            sent = factory.return_value.request.call_args
            self.assertEqual(sent.args, ('POST', '/v1/chat/completions'))
            self.assertEqual(sent.kwargs['headers']['Authorization'], 'Bearer synthetic')
            self.assertAlmostEqual(request.usage['cost'], .0016)
            factory.return_value.close.assert_called_once()

    def test_classification_interruption_keeps_domain_claim_on_restart(self):
        from job_agent.service.reply_classification import classify_pending
        from job_agent.store import Store
        self.config.engine.monitor.classification_model_enabled = True
        with Store() as store:
            job = store.upsert_job(platform='boss', platform_job_id='synthetic')
            store.add_reply(job, message_id='synthetic-message', direction='inbound',
                            body='聊聊背景', id_origin='platform')
            with patch('job_agent.service.reply_classification.request_completion', side_effect=KeyboardInterrupt()) as fake:
                with self.assertRaises(KeyboardInterrupt):
                    classify_pending(store, self.config)
                classify_pending(store, self.config)
                fake.assert_called_once()
            self.assertEqual(store.list_replies()[0]['classification_error'], 'worker_interrupted')


class ScoringRequestBoundaryTests(unittest.TestCase):
    # Reuse the public synthetic job/run fixture; never read the owner's data.
    from tests import test_scoring as fixtures
    setUp = fixtures.ScoringTest.setUp
    start = fixtures.ScoringTest.start

    def test_interrupted_scoring_cannot_pay_again_after_restart(self):
        from job_agent.service import scoring
        run = self.start()
        with patch.object(scoring, 'request_completion', side_effect=KeyboardInterrupt()) as fake:
            with self.assertRaises(KeyboardInterrupt):
                scoring.execute_run(run)
            scoring.execute_run(run)
            fake.assert_called_once()
        self.assertEqual(scoring.scoring_runs()['runs'][0]['items'][0]['status'], 'unverified')
        self.assertEqual(scoring.preview_scoring([str(self.a)])['estimated_requests'], 0)

    def test_scoring_denied_reservation_is_publicly_blocked(self):
        from job_agent.service import scoring
        with (self.home/'config.yaml').open('a') as stream:
            stream.write('llm:\n  budget:\n    daily_calls: 0\n')
        run = self.start()
        with patch.object(scoring, 'request_completion') as fake:
            scoring.execute_run(run)
            fake.assert_not_called()
        item = scoring.scoring_runs()['runs'][0]['items'][0]
        self.assertEqual((item['status'], item['error_code']), ('blocked', 'daily_budget_exhausted'))
