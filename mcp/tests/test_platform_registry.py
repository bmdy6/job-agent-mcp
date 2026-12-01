from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from job_agent.config.monitor import MonitorSettings
from job_agent.platforms import registry
from job_agent.platforms.spec import SPECS


class ReplyRegistryTests(unittest.TestCase):
    def test_reply_registry_covers_existing_platforms(self):
        sources = getattr(registry, 'REPLY_SOURCES', {})
        self.assertEqual(set(sources), set(SPECS))
        for platform, source in sources.items():
            with self.subTest(platform=platform):
                self.assertEqual(source().platform, platform)

    def test_monitor_constructs_only_selected_sources_without_browser_access(self):
        from job_agent.monitor.runtime import create_sources
        browser = Mock()
        selected = SimpleNamespace(platform='nowcoder')
        factory = Mock(return_value=selected)
        unused = Mock(side_effect=AssertionError('Unselected source constructed'))
        with patch.dict(registry.REPLY_SOURCES, {'nowcoder': factory, 'boss': unused}):
            sources = create_sources(browser, MonitorSettings(platforms=['nowcoder']))
        self.assertEqual(sources, [selected])
        factory.assert_called_once_with()
        unused.assert_not_called()
        self.assertEqual(browser.mock_calls, [])

    def test_monitor_keeps_constructor_failure_and_identity_mismatch_isolated(self):
        from job_agent.monitor.runtime import create_sources, UnavailableSource
        for source in (Mock(side_effect=ValueError('fixture')),
                       Mock(return_value=SimpleNamespace(platform='zhilian'))):
            with self.subTest(source=source), patch.dict(registry.REPLY_SOURCES, {'boss': source}):
                sources = create_sources(Mock(), MonitorSettings(platforms=['boss']))
                self.assertEqual(len(sources), 1)
                self.assertIsInstance(sources[0], UnavailableSource)
                self.assertEqual(sources[0].platform, 'boss')
