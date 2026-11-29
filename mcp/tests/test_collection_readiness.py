import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from job_agent.store import Store
from job_agent.store.collection import CollectionRepository
from job_agent.service.collection import check_collection


class CollectionReadinessTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        env=patch.dict(os.environ,JOB_AGENT_HOME=temp.name);env.start();self.addCleanup(env.stop)
        Path(temp.name,'config.yaml').write_text('collect:\n  platforms:\n    boss:\n      enabled: true\n    liepin:\n      enabled: false\n')

    def test_explicit_disabled_platform_is_reported_instead_of_silently_omitted(self):
        with patch('job_agent.browser.ego.EgoBrowser',side_effect=AssertionError('no browser')):
            result=check_collection(['boss','liepin'])
        self.assertFalse(result['ok'])
        self.assertEqual(result['platforms'],['boss'])
        self.assertEqual(result['disabled_platforms'],['liepin'])
        self.assertEqual(result['requested_platforms'],['boss','liepin'])

    def test_old_risk_error_does_not_become_a_current_pause(self):
        with Store() as store:CollectionRepository(store).error('boss','risk_control')
        result=check_collection(['boss'])
        self.assertEqual(result['errors']['boss'],'risk_control')
        self.assertEqual(result['errors_scope'],'last_collection_attempt')
        self.assertEqual(result['paused_platforms'],{})
        self.assertTrue(result['ok'])

    def test_current_pause_prevents_ready_without_erasing_evidence(self):
        with Store() as store:store.pause_platform('boss','risk_control')
        result=check_collection(['boss'])
        self.assertFalse(result['ok'])
        self.assertEqual(result['paused_platforms']['boss'],'risk_control')
        with Store() as store:self.assertIn('boss',store.paused_platforms())
