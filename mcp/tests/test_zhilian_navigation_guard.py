import unittest
from unittest.mock import Mock
from job_agent.platforms.zhilian import pages
from job_agent.platforms.zhilian.protected_review import read_greeting_stamp
from job_agent.platforms.zhilian.receipt_reader import read_greeting
from job_agent.browser.base import PageTimeout


class NavigationGuardTests(unittest.TestCase):
    def test_explicit_risk_and_login_stop_before_waiting_for_missing_list(self):
        for state, error in [({'risk': True}, pages.RiskControl),
                             ({'login_required': True}, pages.LoginRequired)]:
            for protected in (False, True):
                with self.subTest(state=state, protected=protected):
                    page = Mock();page.evaluate.return_value = state
                    page.wait_for.side_effect = PageTimeout('list absent')
                    space = Mock();space.new_page.return_value = page
                    browser = Mock();browser.space.return_value = space
                    with self.assertRaises(error):
                        if protected: read_greeting_stamp(browser, 'fixture', {})
                        else: read_greeting(space, {})
                    page.wait_for.assert_not_called()
                    page.close.assert_called_once()

    def test_unknown_hydration_state_does_not_claim_login_failure(self):
        for protected in (False, True):
            page = Mock();page.evaluate.return_value = {'logged_in': False}
            page.wait_for.side_effect = PageTimeout('still loading')
            space = Mock();space.new_page.return_value = page
            browser = Mock();browser.space.return_value = space
            with self.assertRaises(PageTimeout):
                if protected: read_greeting_stamp(browser, 'fixture', {})
                else: read_greeting(space, {})
            page.wait_for.assert_called_once()
            page.close.assert_called_once()
