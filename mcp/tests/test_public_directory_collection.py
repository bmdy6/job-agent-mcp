from types import SimpleNamespace
from unittest.mock import Mock
import test_collect
from test_collect import Source
from job_agent.browser.base import RiskControl
from job_agent.collect.runner import Collector
from job_agent.config.collect import CollectSettings
from job_agent.engine.rate import RateDeferred
from job_agent.store.automation import AutomationRepository
import unittest


class PublicDirectoryCollectionTests(unittest.TestCase):
    setUp=test_collect.CollectTest.setUp

    def run_one(self, platform, source=None):
        source=source or Source(platform)
        settings=CollectSettings(keywords=['AI'],cities=['上海'],fetch_jd=False,
            platforms={platform:{'enabled':True,'daily_page_limit':1}})
        check=Mock(side_effect=RateDeferred('login_required'))
        safety=SimpleNamespace(require=check,repo=AutomationRepository(self.store))
        result=Collector(self.browser,[source],self.repo,settings,
            safety=safety,alert=lambda *a:None).run()
        return result,check,source

    def test_public_maimai_directory_does_not_require_an_app_login(self):
        result,check,source=self.run_one('maimai')
        self.assertEqual(result['platforms']['maimai']['jobs'],2)
        self.assertEqual(result['failed'],0)
        check.assert_not_called()
        self.assertEqual(len(source.calls),1)

    def test_private_platforms_keep_their_login_preflight(self):
        result,check,source=self.run_one('boss')
        self.assertEqual(result['platforms']['boss']['error'],'login_required')
        check.assert_called_once_with('boss')
        self.assertEqual(source.calls,[])

    def test_public_directory_still_persists_risk_pauses(self):
        source=Source('maimai')
        source.search=Mock(side_effect=RiskControl('visible challenge'))
        result,check,_=self.run_one('maimai',source)
        self.assertEqual(result['platforms']['maimai']['error'],'risk_control')
        self.assertIn('maimai',self.store.paused_platforms())
