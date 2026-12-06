"""Local gateway contracts; all requests use synthetic connections."""
import json
import unittest
from unittest.mock import MagicMock, patch

from job_agent.config import Settings
from job_agent.config.llm import ModelSettings, provider_settings, resolve_model
from job_agent.config.scoring import ScoringSettings
from job_agent.service import model_requests, scoring


class LoopbackGatewayTests(unittest.TestCase):
    def test_url_policy_for_all_model_settings(self):
        for cls in (ModelSettings, ScoringSettings):
            for url in ('https://api.deepseek.com/v1', 'http://127.0.0.1:3001/v1',
                        'http://localhost/v1', 'http://[::1]:3001/v1'):
                with self.subTest(cls=cls.__name__, url=url):
                    self.assertEqual(cls(base_url=url+'/').base_url, url)
            for url in ('http://example.com/v1', 'http://192.168.1.1/v1',
                        'http://127.0.0.2/v1', 'http://localhost.example.com/v1',
                        'http://127.0.0.1.example.com/v1', 'ftp://localhost/v1',
                        'https:///v1', 'http://user@localhost/v1',
                        'http://:password@localhost/v1', 'http://@localhost/v1',
                        'https://user@example.com/v1', 'http://localhost/v1?key=secret',
                        'https://example.com/v1#fragment', 'http://localhost/v1#fragment'):
                with self.subTest(cls=cls.__name__, url=url), self.assertRaises(ValueError):
                    cls(base_url=url)

    def test_notify_ai_url_is_validated_when_resolving_model(self):
        for url in ('https://api.deepseek.com/v1', 'http://127.0.0.1:3001/v1'):
            config = Settings(notify={'ai': {'base_url': url, 'model': 'fixture'}})
            self.assertEqual(resolve_model(config, 'draft_reply').base_url, url)
        for url in ('http://example.com/v1', 'http://user@localhost/v1'):
            config = Settings(notify={'ai': {'base_url': url, 'model': 'fixture'}})
            with self.assertRaises(ValueError):
                resolve_model(config, 'draft_reply')

    def test_named_provider_settings_and_null_tier_payload(self):
        for url in ('https://api.deepseek.com/v1', 'http://127.0.0.1:3001/v1'):
            with self.subTest(url=url):
                model = ModelSettings(base_url=url, model='fixture', service_tier=None)
                config = Settings(llm={'models': {'gateway': model},
                                      'scoring': {'model_ref': 'gateway'}})
                settings = provider_settings(config, 'scoring')
                self.assertEqual((settings.base_url, settings.model, settings.service_tier),
                                 (url, 'fixture', None))
                factory = MagicMock()
                response = factory.return_value.getresponse.return_value
                response.status = 200
                response.getheaders.return_value = []
                response.read.return_value = b'{}'
                model_requests.request_completion({'model': settings.model, 'service_tier': None},
                    settings, 'synthetic', connection_factory=factory)
                factory.assert_called_once_with('127.0.0.1' if url.startswith('http:') else 'api.deepseek.com',
                    3001 if url.startswith('http:') else 443, timeout=settings.connect_timeout_seconds)
                self.assertEqual(json.loads(factory.return_value.request.call_args.kwargs['body']),
                                 {'model': 'fixture'})

    def test_default_transport_and_scoring_wrapper_choose_scheme_and_port(self):
        for module in (model_requests, scoring):
            for url, host, port, scheme in (
                    ('http://localhost/v1', 'localhost', 80, 'HTTPConnection'),
                    ('http://[::1]:3001/v1', '::1', 3001, 'HTTPConnection'),
                    ('https://example.com/v1', 'example.com', 443, 'HTTPSConnection'),
                    ('https://example.com:8443/v1', 'example.com', 8443, 'HTTPSConnection')):
                with self.subTest(module=module.__name__, url=url), \
                        patch.object(module, 'HTTPConnection') as http, \
                        patch.object(module, 'HTTPSConnection') as https:
                    factory = http if scheme == 'HTTPConnection' else https
                    response = factory.return_value.getresponse.return_value
                    response.status = 200
                    response.getheaders.return_value = []
                    response.read.return_value = b'{}'
                    settings = ScoringSettings(base_url=url)
                    module.request_completion({}, settings, 'synthetic')
                    factory.assert_called_once_with(host, port, timeout=settings.connect_timeout_seconds)
                    (https if factory is http else http).assert_not_called()
                    factory.return_value.close.assert_called_once()
                    self.assertEqual(factory.return_value.request.call_args.args,
                                     ('POST', '/v1/chat/completions'))
