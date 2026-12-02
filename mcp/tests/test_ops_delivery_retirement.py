"""Synthetic history reconciliation; never opens a production store."""
import copy
import unittest
from unittest.mock import Mock
from tests import test_auto_ops as fixtures
from job_agent.ops import incidents
from job_agent.ops.check import problem
from job_agent.ops.controller import Controller

AT, stamp = fixtures.AT, fixtures.stamp


class RetirementTests(unittest.TestCase):
    setUp = fixtures.OpsTests.setUp
    job = fixtures.OpsTests.job

    def candidate(self, reason='still_unknown', status='unverified', kind='reconcile'):
        jid = self.job()
        self.store.record_delivery(jid, status=status, reason_code=reason,
                                   kind=kind, created_at=stamp(AT-60))
        f = problem('boss', reason, 'mcp/job_agent/platforms/boss/apply.py')
        f.update(last_seen=AT-60, source_window='2026-11-30')
        control = Controller(self.store, self.config, self.home, github=Mock())
        item, _ = incidents.intake(control.data, f, self.config.ops.rules, AT,
                                   f['source_window'], cumulative=True)
        return control, item, jid

    def test_legacy_reconciliation_and_snapshot_retire_idempotently(self):
        for reason, status, kind in [('still_unknown', 'unverified', 'reconcile'),
                                     ('risk_control', 'pending', 'attempt')]:
            with self.subTest(reason=reason):
                control, item, _ = self.candidate(reason, status, kind)
                self.store.pause_platform('boss', 'ops_deep_suspended')
                before = self.store.paused_platforms()
                self.assertEqual(control.retire_delivery_diagnostics(AT), 1)
                self.assertEqual(item['phase'], 'resolved')
                self.assertEqual(control.retire_delivery_diagnostics(AT), 0)
                self.assertEqual(self.store.paused_platforms(), before)
                control.github.assert_not_called()
                self.assertEqual(control.github.mock_calls, [])

    def test_multiple_contributions_across_historical_day_windows(self):
        control=Controller(self.store,self.config,self.home,github=Mock())
        jid=self.job()
        for day,cutoff in [('2026-11-29',AT-86460),('2026-11-30',AT-60)]:
            for offset in (60,0):
                self.store.record_delivery(jid,status='sent',reason_code='sent_confirmed',
                                           kind='reconcile',created_at=stamp(cutoff-offset))
            f=problem('boss','sent_confirmed','mcp/job_agent/platforms/boss/apply.py',count=2)
            f.update(last_seen=cutoff,source_window=day)
            item,_=incidents.intake(control.data,f,self.config.ops.rules,AT,day,cumulative=True)
        self.assertEqual(item['count'],4)
        self.assertEqual(control.retire_delivery_diagnostics(AT),1)
        self.assertEqual(control.retire_delivery_diagnostics(AT),0)

    def test_genuine_mixed_active_and_unmatched_history_remain(self):
        control, original, jid = self.candidate('risk_control', 'pending', 'attempt')
        for patch in ({'attempts':1}, {'phase':'fixing'}, {'phase':'held'}, {'pr':17}, {'pr_identity':{'number':17}},
                      {'task':'synthetic'}, {'uncertain_workers':[{}]}, {'mutation_intent':{'action':'merge'}},
                      {'sources':{'unsupported':1}}, {'count':2}, {'source_times':{'2026-11-30':AT-59}},
                      {'finding':{**original['finding'], 'location':'mcp/job_agent/other.py'}}):
            with self.subTest(patch=patch):
                item = copy.deepcopy(original); item.update(patch)
                control.data['items'] = {original['finding']['fingerprint']:item}
                self.assertEqual(control.retire_delivery_diagnostics(AT), 0)
                self.assertEqual(item['phase'], patch.get('phase','queued'))
        control.data['items'] = {original['finding']['fingerprint']:original}
        self.store.record_delivery(jid,status='failed',reason_code='risk_control',created_at=stamp(AT-120))
        self.assertEqual(control.retire_delivery_diagnostics(AT), 0)
        self.assertEqual(original['phase'], 'queued')

    def test_same_code_log_source_prevents_retirement(self):
        control, item, _ = self.candidate()
        logs = self.home/'logs'; logs.mkdir()
        import json
        (logs/'daily.log').write_text(json.dumps({'time':stamp(AT-60),'platform':'boss',
            'reason_code':'still_unknown','location':'mcp/job_agent/platforms/boss/apply.py'})+'\n')
        self.assertEqual(control.retire_delivery_diagnostics(AT), 0)
        self.assertEqual(item['phase'],'queued')

    def test_trusted_issue_closure_and_remote_failure_preserve_retirement(self):
        from job_agent.ops.controller import state
        from job_agent.ops.github import GitHubRemoteError
        control, item, _ = self.candidate()
        fp=item['finding']['fingerprint']
        item.update(issue=9,issue_repository='owner/repo')
        control.github.api.return_value={'id':18}
        control.github.issues.return_value=[{**fixtures.issue_fixture(9,fp),
                                            'labels':[{'name':'auto-ops'}]}]
        control.retire_delivery_diagnostics(AT)
        control.github.close_issue.side_effect=GitHubRemoteError('unavailable')
        with control.remote_step('assign_issues'):
            control.assign_issues(create=False)
        self.assertEqual(item['phase'],'resolved')
        self.assertFalse(item['issue_closed'])
        self.assertEqual(state(self.store)['items'][fp]['phase'],'resolved')
        control.github.close_issue.side_effect=None
        control.assign_issues(create=False)
        self.assertTrue(item['issue_closed'])
        self.assertEqual(control.retire_delivery_diagnostics(AT),0)
        control.github.close_issue.reset_mock()
        control.assign_issues(create=False)
        control.github.close_issue.assert_not_called()
        control.github.create_issue.assert_not_called()

    def test_missing_rows_and_unsupported_delivery_sources_remain(self):
        control,item,_=self.candidate()
        item['sources']={'2026-11-29':1}; item['source_times']={'2026-11-29':AT-86400}
        item['first_seen']=item['last_seen']=AT-86400
        self.assertEqual(control.retire_delivery_diagnostics(AT),0)
        self.assertEqual(item['phase'],'queued')

    def test_same_code_non_bookkeeping_delivery_is_not_disposed(self):
        control,item,jid=self.candidate()
        self.store.record_delivery(jid,status='unverified',reason_code='still_unknown',
                                   kind='attempt',created_at=stamp(AT-120))
        self.assertEqual(control.retire_delivery_diagnostics(AT),0)
        self.assertEqual(item['phase'],'queued')

    def test_wrong_repository_never_closes_issue(self):
        control,item,_=self.candidate()
        item.update(issue=9,issue_repository='other/repo')
        control.retire_delivery_diagnostics(AT)
        control.github.api.return_value={'id':18}
        control.github.issues.return_value=[]
        control.assign_issues(create=False)
        control.github.close_issue.assert_not_called()
        self.assertFalse(item['issue_closed'])

    def test_normal_tick_retires_before_queue_admission(self):
        from unittest.mock import patch
        control,item,_=self.candidate()
        self.config.ops.auto_fix=True
        control.github.api.return_value={'id':18}
        control.github.issues.return_value=[]
        control.github.prs.return_value=[]
        control.fixer=Mock(side_effect=AssertionError('retired work must never start'))
        with patch.object(control,'circuit_breaker'), patch.object(control,'retry_suspensions'), \
             patch.object(control,'reconcile_fixers'), patch.object(control,'verify'):
            control.tick(AT)
        self.assertEqual(item['phase'],'resolved')
        control.fixer.assert_not_called()
        control.github.create_issue.assert_not_called()
