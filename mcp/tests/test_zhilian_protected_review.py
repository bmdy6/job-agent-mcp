import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from contextlib import nullcontext
from job_agent.store import Store


class ProtectedReviewTests(unittest.TestCase):
    def test_only_ops_hold_can_be_reviewed_and_apply_is_append_only_cas(self):
        from job_agent.service.zhilian_review import review
        from job_agent.store.reconciliation import apply_results
        for reason in ('risk_control', 'unexpected_redirect', 'ops_deep_suspended'):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'jobs.sqlite3'
                with Store(path) as store:
                    jid = store.upsert_job(platform='zhilian', platform_job_id='J1', company='Example', title='Engineer', url='https://www.zhaopin.com/jobdetail/J1.htm')
                    store.record_delivery(jid, status='unverified', reason_code='application_confirmed_greeting_unknown', greeting='hello', created_at='2026-11-27T02:00:00+00:00')
                    store.pause_platform('zhilian', reason)
                    before = store.list_deliveries()
                    output = Path(tmp) / 'review.json'
                    with patch('job_agent.service.zhilian_review.wait_platform', return_value=nullcontext()):
                        if reason != 'ops_deep_suspended':
                            with self.assertRaises(ValueError):
                                review(path, output, [jid], read=lambda *args: self.fail('risk hold accessed'))
                            continue
                        review(path, output, [jid], read=lambda *args: 1795744800)
                    import json
                    report = json.loads(output.read_text())
                    self.assertEqual(apply_results(path, report)['added'], 1)
                    apply_results(path, report, apply=True)
                    self.assertEqual(store.list_deliveries()[:len(before)], before)
                    self.assertEqual(store.paused_platforms()['zhilian'], reason)
                    self.assertEqual(apply_results(path, report, apply=True)['added'], 0)

    def test_changed_pause_rejects_pending_positive_artifact(self):
        from job_agent.service.zhilian_review import review
        from job_agent.store.reconciliation import apply_results
        import json
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'jobs.sqlite3'
            with Store(path) as store:
                jid = store.upsert_job(platform='zhilian', platform_job_id='J1', company='Example', title='Engineer', url='https://www.zhaopin.com/jobdetail/J1.htm')
                store.record_delivery(jid, status='unverified', reason_code='application_confirmed_greeting_unknown', greeting='hello', created_at='2026-11-27T02:00:00+00:00')
                store.pause_platform('zhilian', 'ops_deep_suspended')
                output = Path(tmp) / 'review.json'
                with patch('job_agent.service.zhilian_review.wait_platform', return_value=nullcontext()):
                    review(path, output, [jid], read=lambda *args: 1795744800)
                report = json.loads(output.read_text())
                store.pause_platform('zhilian', 'risk_control')
                before = store.list_deliveries()
                with self.assertRaisesRegex(ValueError, 'pause changed'):
                    apply_results(path, report, apply=True)
                self.assertEqual(store.list_deliveries(), before)

    def test_positive_code_cannot_convert_other_current_states(self):
        from job_agent.store.reconciliation import candidates, apply_results
        from job_agent.service.reconcile import artifact
        from job_agent.platforms.reconciliation import evidence
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'jobs.sqlite3') as store:
            jid = store.upsert_job(platform='zhilian', platform_job_id='J1', company='Example', title='Engineer', url='https://www.zhaopin.com/jobdetail/J1.htm')
            store.record_delivery(jid, status='unverified', reason_code='effect_error', created_at='2026-11-27T02:00:00+00:00')
            store.pause_platform('zhilian', 'ops_deep_suspended')
            token = list(store.connection.execute("SELECT reason,paused_at FROM platform_pauses WHERE platform='zhilian'").fetchone())
            result = evidence('sent_confirmed', 'zhilian_outgoing_message', receipt_at=1795744800)
            result['evidence']['pause_token'] = token
            report = artifact(candidates(store.path, statuses=['unverified']), [result])
            with self.assertRaisesRegex(ValueError, 'same uncertain greeting'):
                apply_results(store.path, report, apply=True)

    def test_missing_or_out_of_window_evidence_cannot_become_success(self):
        from job_agent.platforms.zhilian.protected_review import read_greeting_stamp
        class Page:
            closed = False
            messages = 0
            def goto(self, *a, **kw): pass
            def wait_for(self, *a, **kw): pass
            def close(self): self.closed = True
            def evaluate(self, script):
                if 'zhilian.list' in script:
                    return {'rows': [{'jobNumber': 'J1', 'sessionId': 'S1'}]}
                if 'select_existing_session' in script: return True
                if 'zhilian.messages' in script:
                    self.messages += 1
                    return {'messages': [{'msg': {'idServer': 'M1', 'time': 1795744801,
                        'fromMe': True, 'flow': 'out', 'type': 'text', 'sendState': 'success', 'body': 'hello'},
                        'session': {'sessionId': 'S1', 'jobNumber': 'J1'}}]} if self.messages >= 2 else {'messages': []}
                return {'end': True, 'position': 0}
        from unittest.mock import Mock
        for attempted, succeeds in [(1795744800, True), (1795740000, False)]:
            page = Page()
            browser = Mock();browser.space.return_value.new_page.return_value = page
            stamp = read_greeting_stamp(browser, 'fixture', {'platform_job_id': 'J1', 'greeting': 'hello', 'attempted_at': attempted}, clock=lambda: 1795744900, sleep=lambda _: None)
            self.assertEqual(stamp is not None, succeeds)
            self.assertTrue(page.closed)

    def test_history_scan_is_bounded_and_finds_later_loaded_target(self):
        from job_agent.platforms.zhilian.protected_review import find_session
        class Page:
            reads = 0
            def evaluate(self, script):
                if 'zhilian.list' in script:
                    self.reads += 1
                    return {'rows': [{'jobNumber': 'J1', 'sessionId': 'S1'}] if self.reads >= 3 else []}
                return {'end': self.reads >= 5, 'position': self.reads}
        page = Page()
        self.assertEqual(find_session(page, 'J1', sleep=lambda _: None)['sessionId'], 'S1')
        page = Page()
        self.assertIsNone(find_session(page, 'absent', sleep=lambda _: None))
        self.assertLessEqual(page.reads, 30)
        class Ambiguous(Page):
            def evaluate(self, script):
                if 'zhilian.list' in script:
                    self.reads += 1
                    return {'rows': [{'jobNumber': 'J1', 'sessionId': 'S1' if self.reads < 4 else 'S2'}]}
                return {'end': self.reads >= 5, 'position': self.reads}
        self.assertIsNone(find_session(Ambiguous(), 'J1', sleep=lambda _: None))
        class Unbounded(Page):
            def evaluate(self, script):
                if 'zhilian.list' in script:
                    self.reads += 1
                    return {'rows': [{'jobNumber': 'J1', 'sessionId': 'S1'}]}
                return {'end': False, 'position': self.reads}
        unbounded = Unbounded()
        self.assertIsNone(find_session(unbounded, 'J1', sleep=lambda _: None))
        self.assertEqual(unbounded.reads, 30)
        unavailable = Mock()
        unavailable.evaluate.return_value = {'unavailable': True}
        self.assertIsNone(find_session(unavailable, 'J1', sleep=lambda _: None))

    def test_live_reader_waits_for_new_row_and_exact_message_without_history_scroll(self):
        from job_agent.platforms.zhilian.receipt_reader import read_greeting
        from unittest.mock import Mock
        class Page:
            lists = 0
            messages = 0
            selected = 0
            closed = False
            def goto(self, *a, **kw): pass
            def wait_for(self, *a, **kw): pass
            def close(self): self.closed = True
            def evaluate(self, script):
                if 'scrollTop' in script: raise AssertionError('live path scanned history')
                if 'zhilian.list' in script:
                    self.lists += 1
                    return {'rows': [] if self.lists == 1 else [{'jobNumber': 'J1', 'sessionId': 'S1'}]}
                if 'select_existing_session' in script:
                    self.selected += 1
                    return True
                if 'zhilian.messages' in script:
                    self.messages += 1
                    return {'messages': [] if self.messages == 1 else [{'msg': {
                        'idServer': 'M1', 'time': 1795744801, 'fromMe': True, 'flow': 'out',
                        'type': 'text', 'sendState': 'success', 'body': 'hello'},
                        'session': {'sessionId': 'S1', 'jobNumber': 'J1'}}]}
                return {}
        page = Page();space = Mock();space.new_page.return_value = page
        self.assertTrue(read_greeting(space, {'platform_job_id': 'J1', 'greeting': 'hello',
            'attempted_at': 1795744800}, clock=lambda: 1795744900, sleep=lambda _: None))
        self.assertEqual(page.selected, 1)
        self.assertEqual(page.lists, 2)
        self.assertEqual(page.messages, 2)
        self.assertTrue(page.closed)
