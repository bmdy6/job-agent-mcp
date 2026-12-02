"""Synthetic normal-entry regressions for pauses cleared during collection."""
import os
from copy import deepcopy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from job_agent.browser.base import FakeBrowser, BrowserError, SpaceUnavailable
from job_agent.collect.runner import Collector
from job_agent.config import Settings
from job_agent.platforms.pause import pause_status
from job_agent.platforms.session import SessionResult
from job_agent.service.daily import daily_once
from job_agent.service.safety import PlatformSafety
from job_agent.store import SQLiteDeliveryStore
from job_agent.store.collection import CollectionRepository


class DailyClearedPauseTest(unittest.TestCase):
    def run_round(self, platform='zhilian', reason='ops_deep_suspended', *,
                  resume=True, hazard=None, replacement=None, daily_limit=1, space_failure=False, uncertain=False, extra_metrics=False, runtime=False, unmarked=False, safety_failure=False):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'JOB_AGENT_HOME': tmp}):
            cfg = Settings(daily={'enabled': True, 'deliver_enabled': True},
                notify={'enabled': False, 'delivery_summary': False},
                engine={'backend': 'own', 'dry_run': False, 'live_send_enabled': True,
                        'platforms': {platform: {'enabled': True, 'greeting': '您好',
                            'greeting_max_length': 10, 'attachment_name': 'synthetic.pdf',
                            'daily_limit': daily_limit, 'interval_seconds': 0}}},
                collect={'keywords': ['synthetic'], 'cities': ['上海'],
                         'platforms': {p: {'enabled': True} for p in (platform, 'boss')}})
            calls, searches, snapshots = [], [], []
            with SQLiteDeliveryStore(Path(tmp) / 'jobs.sqlite3', dry_run=False) as store:
                for n in range(2):
                    store.upsert_job(platform=platform, platform_job_id=f'old-{n}',
                        company=f'Synthetic {n}', title=f'Engineer {n}', url=f'https://example.invalid/{n}')
                if uncertain:
                    from job_agent.engine.models import Job, Status, Reason
                    cfg.engine.stop_on_unverified = True
                    job = Job(platform, 'old-0', 'https://example.invalid/0')
                    token = store.create_batch([job], {platform: '您好'}, 'synthetic.pdf', cfg.engine.model_dump())
                    store.confirm_batch(token, config=cfg.engine.model_dump(), daily=True)
                    store.prepare_run(cfg.engine.model_dump(), batch_token=token)
                    store.update(job, Status.UNVERIFIED, Reason.EFFECT_ERROR, time.time())
                store.pause_platform(platform, reason)

                def authenticated_resume():
                    safety = PlatformSafety(FakeBrowser(), store, cfg,
                        check=lambda *a, **kw: SessionResult(platform, True, '', logged_in=True))
                    self.assertTrue(safety.resume(platform)['resumed'])

                class Source:
                    def __init__(self, name): self.platform = name
                    def search(self, space, query):
                        searches.append(self.platform)
                        if self.platform == platform:
                            if hazard:
                                error = BrowserError('synthetic failure')
                                error.code = hazard
                                raise error
                            raise AssertionError('paused source must not access the site')
                        if resume:
                            authenticated_resume()
                        if space_failure:
                            raise SpaceUnavailable('synthetic independent space failure')
                        if replacement:
                            store.pause_platform(platform, replacement)
                        return []

                def collect_direct():
                    if hazard:
                        # Pause existed at daily entry but cleared before this platform ran.
                        # Its later real error must not be mistaken for a skipped source.
                        authenticated_resume()
                    result = Collector(FakeBrowser(), [Source(platform), Source('boss')],
                        CollectionRepository(store), cfg.collect, sleep=lambda _: None, seed=0).run()
                    if unmarked:
                        result['platforms'][platform].pop('pause_origin', None)
                    if extra_metrics:
                        result['platforms'][platform]['harmless_metric'] = 42
                    snapshots.append(deepcopy(result))
                    return result

                def collect():
                    if not runtime:
                        return collect_direct()
                    from job_agent.collect.runtime import collect_once
                    if hazard:
                        authenticated_resume()
                    # Exercise the production composition and its result projection, offline.
                    with patch('job_agent.collect.runtime.load_config', return_value=cfg), \
                         patch('job_agent.collect.runtime.create_sources',
                               return_value=[Source(platform), Source('boss')]), \
                         patch('job_agent.browser.ego.EgoBrowser', return_value=FakeBrowser()), \
                         patch('job_agent.service.safety.PlatformSafety') as safety:
                        if safety_failure:
                            error = BrowserError('synthetic safety failure')
                            error.code = hazard
                            def require(name):
                                if name == platform:
                                    raise error
                            safety.return_value.require.side_effect = require
                        result = collect_once()
                    snapshots.append(deepcopy(result))
                    return result

                def confirm(db, config, token, **kwargs):
                    # Observe the real planner's immutable batch; never invoke an adapter.
                    calls.extend(j.job_id for j in db.batch_jobs(token))

                result = daily_once(config=cfg, collect_fn=collect, confirm_fn=confirm)
                self.assertEqual(result['collection'], snapshots[0])
                pauses = store.paused_platforms()
                again = daily_once(config=cfg, collect_fn=lambda: self.fail('completed day recollected'),
                                   confirm_fn=lambda *a, **k: self.fail('completed day replanned')) if result['status'] == 'completed' else None
                if again:
                    self.assertTrue(again['already_completed'])
                return result, calls, searches, pauses

    def test_authenticated_clear_before_planning_allows_saved_jobs_with_configured_cap(self):
        for platform, reason in [('zhilian', 'ops_deep_suspended'), ('51job', 'risk_control'),
                                 ('zhilian', 'login_required'), ('zhilian', 'maintenance')]:
            with self.subTest(platform=platform, reason=reason):
                result, calls, searches, pauses = self.run_round(platform, reason)
                self.assertEqual(len(calls), 1)
                self.assertEqual(searches, ['boss'])
                self.assertNotIn(platform, pauses)
                self.assertEqual(result['collection']['platforms'][platform]['error'], pause_status(reason))
                self.assertNotIn('stop_reason', result['delivery'][platform])

    def test_still_paused_or_new_hold_remains_blocked(self):
        for resume, replacement in [(False, None), (True, 'risk_control')]:
            with self.subTest(resume=resume, replacement=replacement):
                result, calls, _, pauses = self.run_round(resume=resume, replacement=replacement)
                self.assertEqual(calls, [])
                self.assertIn('zhilian', pauses)
                self.assertEqual(result['delivery']['zhilian']['stop_reason'], pause_status(pauses['zhilian']))

    def test_real_observed_hazards_even_same_pause_status_remain_blocked_after_resume(self):
        for error in ['risk_control', 'login_required', 'browser_error', 'task_space',
                      'space_unavailable', 'ops_deep_suspended', 'login_paused', 'risk_control_paused']:
            with self.subTest(error=error):
                result, calls, _, _ = self.run_round(hazard=error)
                self.assertEqual(calls, [])
                self.assertEqual(result['collection']['platforms']['zhilian']['error'], error)
                self.assertNotIn('pause_origin', result['collection']['platforms']['zhilian'])
                self.assertIn('stop_reason', result['delivery']['zhilian'])

    def test_cleared_pause_does_not_override_configured_zero_limit(self):
        _, calls, _, _ = self.run_round(daily_limit=0)
        self.assertEqual(calls, [])

    def test_independent_space_failure_still_stops_round_after_clear(self):
        result, calls, _, pauses = self.run_round(space_failure=True)
        self.assertEqual(calls, [])
        self.assertNotIn('zhilian', pauses)
        self.assertTrue(result['collection']['stopped'])

    def test_trusted_provenance_tolerates_extra_metrics(self):
        _, calls, _, _ = self.run_round(extra_metrics=True)
        self.assertEqual(len(calls), 1)

    def test_runtime_preserves_collector_provenance_for_daily(self):
        result, calls, searches, _ = self.run_round(runtime=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(searches, ['boss'])
        self.assertEqual(result['collection']['platforms']['zhilian']['pause_origin'],
                         'persisted_before_collection')

    def test_unmarked_same_status_is_blocked_in_daily(self):
        result, calls, _, pauses = self.run_round(unmarked=True)
        self.assertNotIn('zhilian', pauses)
        self.assertEqual(calls, [])
        self.assertIn('stop_reason', result['delivery']['zhilian'])

    def test_runtime_fresh_same_code_cannot_acquire_provenance(self):
        for safety_failure in (False, True):
            with self.subTest(safety_failure=safety_failure):
                result, calls, searches, _ = self.run_round(runtime=True,
                    hazard='ops_deep_suspended', safety_failure=safety_failure)
                self.assertEqual(calls, [])
                self.assertNotIn('pause_origin', result['collection']['platforms']['zhilian'])
                if safety_failure:
                    self.assertNotIn('zhilian', searches)

    def test_ambiguous_snapshot_fails_closed(self):
        from job_agent.service.daily import cleared_collection_pause
        skipped = dict.fromkeys(('pages', 'jobs', 'new', 'refreshed', 'filtered', 'details', 'operations'), 0)
        skipped['error'] = 'ops_deep_suspended'
        trusted = {**skipped, 'pause_origin': 'persisted_before_collection'}
        for stats in [skipped, {'error': 'ops_deep_suspended'},
                      {**skipped, 'pause_origin': 'unknown'},
                      {**trusted, 'error': 'risk_control'},
                      {**trusted, 'error': 'unknown'}]:
            with self.subTest(stats=stats):
                self.assertFalse(cleared_collection_pause('zhilian', stats, {}))
        self.assertFalse(cleared_collection_pause('zhilian', trusted, {'zhilian': 'risk_control'}))

    def test_authenticated_clear_keeps_unknown_effect_cooldown(self):
        result, calls, _, pauses = self.run_round(uncertain=True, daily_limit=3)
        self.assertNotIn('zhilian', pauses)
        self.assertEqual(calls, [])
        self.assertEqual(result['delivery']['zhilian']['stop_reason'], 'unverified_cooldown')
        self.assertEqual(result['status'], 'deferred')
