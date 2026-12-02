"""Synthetic configured-title policy coverage; no platform traffic."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_agent.config import Settings
from job_agent.config.engine import EngineSettings
from job_agent.engine.adapters import FakeAdapter
from job_agent.engine.models import Job, Status, Reason
from job_agent.engine.preflight import FakePreflight
from job_agent.engine.queue import DeliveryEngine
from job_agent.engine.spaces import FakeTaskSpaces
from job_agent.service.deliver import preview
from job_agent.store import SQLiteDeliveryStore

# An opt-in example, not a built-in occupational classifier. Anchors preserve
# technical roles containing the same words. Formatting is explicit in the rule.
ROLE_PATTERN = r'^\s*(?:急招\s*)?[【\[(]?\s*(?:行政\s*[/、]?\s*人事|人事\s*[/、]?\s*行政|行政|人事|人力资源|hrbp)(?:专员(?:助理)?|助理|主管|经理)?\s*[】\])]?\s*(?:\d+\s*[-~]\s*\d+\s*k)?\s*$'


class TitleExclusionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.store = SQLiteDeliveryStore(Path(tmp.name)/'db'); self.addCleanup(self.store.close)
        self.config = Settings(daily={'enabled': True, 'deliver_enabled': True}, engine={
            'platforms': {'boss': dict(enabled=True, greeting='hello', greeting_max_length=20,
                                       daily_limit=20, interval_seconds=0)}})
        self.config.engine.title_exclude_patterns = [ROLE_PATTERN]
        self.adapter = FakeAdapter()
        self.engine = DeliveryEngine(self.store, self.config.engine, {'boss': self.adapter},
                                     FakePreflight(), FakeTaskSpaces())

    def job(self, key, title):
        jid = self.store.upsert_job(platform='boss', platform_job_id=key,
            url='https://example.invalid/'+key, title=title, company='Synthetic '+key,
            jd='Discuss HR systems with HR recruiter', hr_title='HR')
        return jid, Job('boss', key, 'https://example.invalid/'+key)

    def test_default_and_literal_compatibility_and_validation(self):
        from job_agent.engine.title_policy import title_excluded
        cfg = EngineSettings()
        self.assertFalse(title_excluded('行政人事', cfg))
        cfg.title_exclude = ['INTERN', ' ']
        self.assertTrue(title_excluded('intern developer', cfg))
        self.assertFalse(title_excluded('HRBP', cfg))
        with self.assertRaises(ValueError):
            EngineSettings(title_exclude_patterns=['['])

    def test_bare_formatted_and_technical_titles_through_daily_candidates(self):
        blocked = ['行政/人事', '行政人事', 'HRBP', '【行政人事】', '急招 人事专员 8-12K', 'ＨＲＢＰ', '人力资源经理']
        allowed = ['行政人事系统开发工程师', 'HR Systems Developer', 'Software Engineer', '人力资源软件工程师']
        ids = [self.job(str(i), t)[0] for i, t in enumerate(blocked+allowed)]
        exclusions = {}
        candidates = self.store.daily_candidates(self.config.engine, cutoff=0, planning_exclusions=exclusions)
        self.assertEqual({r['id'] for r in candidates}, set(ids[len(blocked):]))
        self.assertEqual(exclusions, {'boss': {'title_excluded': len(blocked)}})
        # daily=True must also enforce policy when fed IDs from a stale plan.
        result = json.loads(preview(self.store, self.config, job_ids=ids, daily=True))
        self.assertEqual({j['job_id'] for j in result['jobs']}, {str(i) for i in range(len(blocked), len(ids))})
        # Explicit manual preview continues to show the exact user's selection.
        self.assertEqual(len(json.loads(preview(self.store, self.config, job_ids=ids))['jobs']), len(ids))

    def test_confirmed_mixed_batch_refresh_at_last_effect_boundary(self):
        bad_id, bad = self.job('bad', 'Software Engineer')
        good_id, good = self.job('good', 'HR Systems Developer')
        token = json.loads(preview(self.store, self.config, job_ids=[bad_id, good_id], daily=True))['token']
        self.store.confirm_batch(token, config=self.config.engine.model_dump(), daily=True)
        original = self.adapter.check_applied
        def refresh():
            if self.adapter.calls.count('open_job') == 1:
                self.store.upsert_job(platform='boss', platform_job_id='bad', title='行政人事')
            return original()
        with patch.object(self.adapter, 'check_applied', side_effect=refresh):
            self.engine.run(batch_token=token)
        records = {r.job.job_id: r for r in self.store.records()}
        self.assertEqual((records['bad'].status, records['bad'].reason.value), (Status.SKIPPED, 'title_excluded'))
        self.assertEqual(records['good'].status, Status.SENT)
        self.assertIsNone(records['bad'].attempted_at)
        self.assertEqual(self.adapter.calls.count('send_greeting'), 1)
        self.assertEqual(self.store.daily_candidates(self.config.engine, cutoff=0), [])
        before = len(self.store.list_deliveries())
        self.engine.run(batch_token=token)
        self.assertEqual(len(self.store.list_deliveries()), before)
        # A legitimate title change can re-enter the daily planner, without
        # rebinding the already sent job in the same immutable batch.
        self.store.upsert_job(platform='boss', platform_job_id='bad', title='Backend Developer')
        self.assertEqual([r['id'] for r in self.store.daily_candidates(self.config.engine, cutoff=0)], [bad_id])
        new = json.loads(preview(self.store, self.config, job_ids=[bad_id], daily=True))['token']
        self.store.confirm_batch(new, config=self.config.engine.model_dump(), daily=True)
        self.engine.run(batch_token=new)
        self.assertEqual(self.adapter.calls.count('send_greeting'), 2)

    def test_queue_filter_before_open_and_no_shadow_of_unknown(self):
        jid, job = self.job('blocked', 'HRBP')
        self.engine.enqueue([job])
        self.engine.run()
        self.assertNotIn('open_job', self.adapter.calls)
        self.assertEqual(self.store.records()[0].reason.value, 'title_excluded')
        self.store.record_delivery(jid, status='unverified', reason_code='effect_error')
        self.store.upsert_job(platform='boss', platform_job_id='blocked', title='Developer')
        self.assertEqual(self.store.daily_candidates(self.config.engine, cutoff=0), [])
        with self.assertRaises(ValueError):
            preview(self.store, self.config, job_ids=[jid], daily=True)

    def test_empty_new_option_keeps_existing_batch_config_hash(self):
        from job_agent.store.delivery import config_hash, canonical
        import hashlib
        old = self.config.engine.model_dump()
        old.pop('title_exclude_patterns')
        old_hash = hashlib.sha256(canonical(old).encode()).hexdigest()
        self.assertEqual(config_hash({**old, 'title_exclude_patterns': []}), old_hash)

    def test_config_change_reconsiders_pre_effect_exclusion(self):
        jid, job = self.job('policy-change', 'HRBP')
        self.engine.enqueue([job]); self.engine.run()
        self.config.engine.title_exclude_patterns = []
        self.assertEqual([r['id'] for r in self.store.daily_candidates(self.config.engine, cutoff=0)], [jid])
        token = json.loads(preview(self.store, self.config, job_ids=[jid], daily=True))['token']
        self.store.confirm_batch(token, config=self.config.engine.model_dump(), daily=True)
        self.engine.run(batch_token=token)
        self.assertEqual(self.adapter.calls.count('send_greeting'), 1)

    def test_old_confirmed_batch_without_new_option_still_executes(self):
        jid, job = self.job('old', 'Developer')
        self.config.engine.title_exclude_patterns = []
        old = self.config.engine.model_dump(); old.pop('title_exclude_patterns')
        token = self.store.create_batch([job], {'boss': 'hello'}, '', old)
        self.store.confirm_batch(token, config=old, daily=True)
        self.engine.run(batch_token=token)
        self.assertEqual(self.store.records()[0].status, Status.SENT)

    def test_pending_uncertain_or_sent_history_is_never_relabelled(self):
        for status, reason in [('unverified', 'effect_error'), ('sent', '')]:
            jid, job = self.job(status, 'HRBP')
            self.engine.enqueue([job])
            self.store.record_delivery(jid, status=status, reason_code=reason)
            before = [dict(r) for r in self.store.list_deliveries()]
            self.engine.run()
            self.assertEqual(self.store.records()[-1].status, Status.PENDING)
            self.assertEqual(self.store.list_deliveries(), before)
        self.assertNotIn('send_greeting', self.adapter.calls)

    def test_registered_live_engine_mixed_confirmed_batch_and_retry(self):
        # Execute the real live queue/dependency/rate/batch APIs. Only browser
        # transport and adapter effects are synthetic; no platform is contacted.
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from unittest.mock import Mock
        from job_agent.browser.base import FakeBrowser
        from job_agent.engine.spaces import TaskSpaces
        from job_agent.platforms.boss.apply import BossAdapter
        from job_agent.platforms.preflight import AdapterPreflight
        with tempfile.TemporaryDirectory() as home, patch.dict('os.environ', JOB_AGENT_HOME=home):
            cfg = self.config.engine.model_copy(deep=True)
            cfg.dry_run = False; cfg.live_send_enabled = True
            cfg.platforms['boss'].rate.interval_seconds = (0, 0)
            cfg.platforms['boss'].rate.allowed_hours = ('00:00', '23:59')
            at = datetime.now(timezone.utc).timestamp()
            with SQLiteDeliveryStore(Path(home)/'db', dry_run=False) as db:
                jobs = [Job('boss', key, 'https://example.invalid/'+key) for key in ('bad', 'good')]
                for job in jobs:
                    db.upsert_job(platform='boss', platform_job_id=job.job_id, url=job.url,
                                  company='Synthetic '+job.job_id, title='Developer')
                token = db.create_batch(jobs, {'boss': 'hello'}, '', cfg.model_dump())
                db.confirm_batch(token, config=cfg.model_dump(), daily=True)
                browser = FakeBrowser(); adapter = BossAdapter(browser, cfg.platforms['boss'])
                adapter.page = None
                engine = DeliveryEngine(db, cfg, {'boss': adapter},
                    AdapterPreflight(browser, {'boss': adapter}), TaskSpaces(browser),
                    safety=SimpleNamespace(require=lambda _: None), clock=lambda: at)
                current = [None]
                def opened(job, space):
                    current[0] = job
                    adapter.page = Mock()
                checks = [0]
                def applied():
                    checks[0] += 1
                    # AdapterPreflight checks first; mutate at final read-only
                    # applied check, after initial queue filtering and identity bind.
                    if current[0].job_id == 'bad' and checks[0] == 2:
                        db.upsert_job(platform='boss', platform_job_id='bad', title='【行政人事】')
                    return False
                with patch.object(adapter, 'open_job', side_effect=opened), \
                     patch.object(adapter, 'check_applied', side_effect=applied), \
                     patch.object(adapter, 'send_greeting') as send, \
                     patch.object(adapter, 'confirm_receipt', return_value=True), \
                     patch.object(adapter, 'close'), \
                     patch('job_agent.platforms.hr.enrich_open_job'):
                    records = engine.run(batch_token=token)
                    self.assertEqual([(r.status.value, r.reason.value) for r in records],
                                     [('skipped', 'title_excluded'), ('sent', '')])
                    self.assertEqual(send.call_count, 1)
                    engine.run(batch_token=token)
                    self.assertEqual(send.call_count, 1)
                    self.assertEqual(len(db.attempt_times('boss')), 1)

    def test_no_configured_preference_does_not_ban_a_career(self):
        self.config.engine.title_exclude_patterns = []
        jid, job = self.job('unconfigured', '行政人事')
        self.engine.enqueue([job]); self.engine.run()
        self.assertEqual(self.store.records()[0].status, Status.SENT)

    def test_legacy_literal_rule_is_also_checked_at_last_boundary(self):
        self.config.engine.title_exclude_patterns = []
        self.config.engine.title_exclude = ['intern']
        jid, job = self.job('literal', 'Developer')
        self.engine.enqueue([job])
        def refresh():
            self.store.upsert_job(platform='boss', platform_job_id='literal', title='INTERN Developer')
            return False
        with patch.object(self.adapter, 'check_applied', side_effect=refresh):
            self.engine.run()
        self.assertEqual(self.store.records()[0].reason.value, 'title_excluded')
        self.assertNotIn('send_greeting', self.adapter.calls)

    def test_automatic_preview_filters_before_top_n_limit(self):
        bad_id, _ = self.job('top-excluded', 'HRBP')
        good_id, _ = self.job('next-eligible', 'Developer')
        self.store.upsert_job(platform='boss', platform_job_id='top-excluded', legacy_score=100)
        self.store.upsert_job(platform='boss', platform_job_id='next-eligible', legacy_score=10)
        self.config.delivery.preview_limit = 1
        result = json.loads(preview(self.store, self.config, daily=True))
        self.assertEqual([job['job_id'] for job in result['jobs']], ['next-eligible'])
