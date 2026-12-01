import unittest
from unittest.mock import Mock, patch

from job_agent.platforms.zhilian import pages
from job_agent.platforms.zhilian.protected_review import find_session, read_greeting_stamp
from job_agent.platforms.zhilian.receipt_reader import read_greeting


class ReviewReaderRegressionTests(unittest.TestCase):
    def test_non_scrollable_list_still_inspects_exact_visible_sessions(self):
        target = {'jobNumber': 'J1', 'sessionId': 'S1'}
        cases = [
            ([target], target),
            ([{'jobNumber': 'other', 'sessionId': 'S0'}, target], target),
            ([], None),
            ([{'jobNumber': 'other', 'sessionId': 'S0'}], None),
            ([{'jobNumber': 'J1'}], None),
            ([target, {'jobNumber': 'J1', 'sessionId': 'S2'}], None),
        ]
        for rows, expected in cases:
            with self.subTest(rows=rows):
                page = Mock()
                def evaluate(script):
                    if script == pages.STATE_JS:
                        return {}
                    if script == pages.LIST_JS:
                        return {'rows': rows}
                    return {'unavailable': True}
                page.evaluate.side_effect = evaluate
                with patch.object(pages, 'guard') as guard:
                    self.assertEqual(find_session(page, 'J1', sleep=lambda _: None), expected)
                scripts = [call.args[0] for call in page.evaluate.call_args_list]
                self.assertEqual(scripts.count(pages.LIST_JS), 1)
                self.assertEqual(sum('scrollTop' in script for script in scripts), 1)
                guard.assert_any_call({'rows': rows})

    def test_navigation_guard_runs_before_list_wait_in_both_readers(self):
        class GuardStop(Exception):
            pass

        for protected in (False, True):
            with self.subTest(protected=protected):
                page = Mock()
                state = {'fixture': 'blocked navigation'}
                page.evaluate.return_value = state
                space = Mock()
                space.new_page.return_value = page
                browser = Mock()
                browser.space.return_value = space
                error = GuardStop('stop before waiting')
                with patch.object(pages, 'guard', side_effect=error) as guard:
                    with self.assertRaises(GuardStop) as caught:
                        if protected:
                            read_greeting_stamp(browser, 'fixture', {})
                        else:
                            read_greeting(space, {})
                self.assertIs(caught.exception, error)
                page.goto.assert_called_once()
                page.evaluate.assert_called_once_with(pages.STATE_JS)
                guard.assert_called_once_with(state)
                page.wait_for.assert_not_called()
                page.close.assert_called_once()
