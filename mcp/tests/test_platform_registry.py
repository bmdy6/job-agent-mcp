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


class DeclarationContractTests(unittest.TestCase):
    def test_identity_aliases_and_tool_schema_remain_compatible(self):
        from typing import get_args
        from job_agent.config import Platform as ConfigPlatform
        from job_agent.config.collect import Platform as CollectPlatform, PLATFORMS
        from job_agent.engine.models import Platform as EnginePlatform
        from job_agent.platforms.base import Platform as SourcePlatform
        from job_agent.server import Platform as ToolPlatform
        for alias in (ConfigPlatform, CollectPlatform, EnginePlatform, SourcePlatform, ToolPlatform):
            self.assertEqual(set(get_args(alias)), set(SPECS))
        self.assertEqual(PLATFORMS, tuple(SPECS))
        self.assertEqual(get_args(ToolPlatform), ('boss', 'liepin', '51job', 'zhilian', 'nowcoder', 'maimai'))

    def test_declarations_match_existing_page_policy_and_factories(self):
        from importlib import import_module
        from job_agent.platforms.session import URLS, HOSTS
        for name, spec in SPECS.items():
            with self.subTest(platform=name):
                self.assertEqual(import_module(f'job_agent.platforms.{spec.module_dir}.pages').GREETING_NEWLINE,
                                 spec.greeting_newline)
                self.assertEqual(URLS[name], spec.session_url)
                self.assertEqual(HOSTS[name], set(spec.session_hosts))
                self.assertEqual(registry.ADAPTERS[name].__name__, spec.adapter_class)
                self.assertEqual(registry.SOURCES[name]().platform, name)
                self.assertTrue(spec.session_projection)

    def test_collection_only_fixture_registers_without_greeting_or_session_name_maps(self):
        from types import ModuleType
        from job_agent.platforms.spec import PlatformSpec
        from job_agent.platforms.greeting import prepare_greeting
        from job_agent.platforms.session import check_session
        from job_agent.platforms.base import JobListing, SearchQuery
        from job_agent.collect.fake import FakeSource
        package = 'job_agent.platforms.synthetic'
        search = ModuleType(package + '.search')
        class SyntheticSource(FakeSource):
            def __init__(self): super().__init__('synthetic')
        search.JobSource = SyntheticSource
        declaration = PlatformSpec('synthetic', 'Synthetic', 'synthetic',
            session_url='https://example.invalid/session', session_hosts=('example.invalid',),
            session_projection='logged_in=true;', reply_source=False)
        with patch.dict('sys.modules', {search.__name__: search}), patch.dict(SPECS, synthetic=declaration):
            adapters, sources, replies = registry.factory_maps({'synthetic': declaration})
            self.assertEqual(adapters, {})
            self.assertEqual(replies, {})
            source = sources['synthetic']()
            rows = source.search(Mock(), SearchQuery('Demo', 'Demo'))
            self.assertIsInstance(rows[0], JobListing)
            self.assertEqual(rows[0].platform, 'synthetic')
            self.assertEqual(prepare_greeting('synthetic', 'a\nb'), 'a；b')
            browser = Mock()
            page = browser.space.return_value.new_page.return_value
            page.evaluate.return_value = dict(logged_in=True, expected_host=True)
            self.assertTrue(check_session(browser, 'synthetic').ok)
            projection = page.evaluate.call_args.args[0]
            self.assertIn('logged_in=true;', projection)
            self.assertIn('example.invalid', projection)
            page.close.assert_called_once()
            from job_agent.engine.resume_contract import resume_block_reason
            self.assertIsNotNone(resume_block_reason('synthetic', SimpleNamespace(enabled=True)))

    def test_actual_source_and_store_contracts_and_fake_defaults(self):
        from job_agent.collect.fake import FakeSource
        from job_agent.platforms.base import JobSource, SearchPageCost, SteppedJobSource, ReplySource, SearchQuery
        from job_agent.engine.store import DeliveryStore
        from job_agent.store.delivery import SQLiteDeliveryStore
        from pathlib import Path
        from job_agent.config import job_agent_home
        for name, factory in registry.SOURCES.items():
            with self.subTest(platform=name):
                source = factory()
                self.assertIsInstance(source, JobSource)
                if name in {'boss', 'zhilian', '51job', 'nowcoder'}:
                    self.assertIsInstance(source, SearchPageCost)
                    self.assertIsInstance(source, SteppedJobSource)
                self.assertIsInstance(registry.REPLY_SOURCES[name](), ReplySource)
        fake = FakeSource('boss')
        query = SearchQuery('Demo', 'Demo')
        self.assertIsInstance(fake, SearchPageCost)
        self.assertEqual(fake.search_page_cost(query), 1)
        steps = fake.search_steps(Mock(), query)
        with self.assertRaises(StopIteration) as done: next(steps)
        self.assertEqual(done.exception.value[0].platform, 'boss')
        store = SQLiteDeliveryStore(Path(job_agent_home()) / 'contract.sqlite3', dry_run=True)
        try:
            self.assertIsInstance(store, DeliveryStore)
        finally:
            store.close()

    def test_protocol_covers_every_engine_store_call(self):
        import ast
        from pathlib import Path
        from job_agent.engine.store import DeliveryStore
        import job_agent.engine.queue as queue
        tree = ast.parse(Path(queue.__file__).read_text())
        calls = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                 and isinstance(node.value, ast.Attribute) and node.value.attr == 'store'
                 and isinstance(node.value.value, ast.Name) and node.value.value.id == 'self'}
        self.assertEqual(calls - set(DeliveryStore.__annotations__) - set(dir(DeliveryStore)), set())

    def test_delivery_maturity_contract(self):
        from job_agent.engine.resume_contract import resume_block_reason
        from job_agent.platforms.spec import SPECS
        self.assertEqual(SPECS['nowcoder'].delivery_maturity, 'verified')
        self.assertTrue(SPECS['nowcoder'].resume_flow_verified)
        self.assertIsNone(resume_block_reason('nowcoder', SimpleNamespace(attachment_name='')))
        self.assertEqual(SPECS['liepin'].delivery_maturity, 'blocked')
        self.assertEqual(SPECS['maimai'].delivery_maturity, 'experimental')
        self.assertFalse(SPECS['maimai'].resume_flow_verified)

    def test_maturity_hold_precedes_live_browser_and_cannot_be_enabled_away(self):
        import tempfile
        from pathlib import Path
        from job_agent.config.engine import EngineSettings
        from job_agent.engine.models import Job, Reason, Status
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.engine.spaces import TaskSpaces
        from job_agent.platforms.preflight import AdapterPreflight
        from job_agent.store.delivery import SQLiteDeliveryStore
        for name in ('liepin', 'maimai'):
            with self.subTest(platform=name), tempfile.TemporaryDirectory() as tmp:
                config = EngineSettings(dry_run=False, live_send_enabled=True,
                    platforms={name: dict(enabled=True, greeting_max_length=1, greeting_mode='none')})
                browser = Mock(side_effect=AssertionError('No live browser access'))
                adapters = registry.create_adapters(browser, config)
                with SQLiteDeliveryStore(Path(tmp)/'live.sqlite3', dry_run=False) as store:
                    job = Job(name, 'synthetic', 'https://example.invalid/job')
                    store.upsert_job(platform=name, platform_job_id=job.job_id, url=job.url,
                                     title='Demo', company='Demo')
                    token = store.create_batch([job], {name: ''}, '', config.model_dump())
                    store.confirm_batch(token, config=config.model_dump())
                    engine = DeliveryEngine(store, config, adapters,
                        AdapterPreflight(browser, adapters), TaskSpaces(browser))
                    rows = engine.run(batch_token=token)
                    self.assertEqual(rows[0].status, Status.PENDING)
                    self.assertEqual(rows[0].reason, Reason.RESUME_FLOW_UNVERIFIED)
                    self.assertIsNone(rows[0].attempted_at)
                    self.assertEqual(browser.mock_calls, [])

    def test_protocol_call_signatures_accept_declared_arguments(self):
        import inspect
        import tempfile
        from pathlib import Path
        from job_agent.platforms.base import JobSource, SearchPageCost, SteppedJobSource, ReplyCursor, ReplySource
        from job_agent.monitor.delta import ConversationCursor
        from job_agent.engine.store import DeliveryStore
        from job_agent.store.delivery import SQLiteDeliveryStore
        def accepts(protocol, instance):
            for name, method in vars(protocol).items():
                if name.startswith('_') or not callable(method): continue
                positional, keywords = [], {}
                for parameter in list(inspect.signature(method).parameters.values())[1:]:
                    if parameter.kind == parameter.KEYWORD_ONLY:
                        keywords[parameter.name] = None
                    else:
                        positional.append(None)
                inspect.signature(getattr(instance, name)).bind(*positional, **keywords)
        for factory in registry.SOURCES.values():
            source = factory()
            accepts(JobSource, source)
            if isinstance(source, SearchPageCost): accepts(SearchPageCost, source)
            if isinstance(source, SteppedJobSource): accepts(SteppedJobSource, source)
        for factory in registry.REPLY_SOURCES.values(): accepts(ReplySource, factory())
        with tempfile.TemporaryDirectory() as tmp, SQLiteDeliveryStore(Path(tmp)/'db', dry_run=True) as store:
            accepts(DeliveryStore, store)
            cursor = ConversationCursor(store, 'boss', 24)
            self.assertIsInstance(cursor, ReplyCursor)
            accepts(ReplyCursor, cursor)

    def test_shared_session_guards_apply_to_every_declaration(self):
        import json
        import shutil
        import subprocess
        from job_agent.platforms.session import check_session
        if not shutil.which('node'): self.skipTest('Node required for session projections')
        for name, spec in SPECS.items():
            browser = Mock()
            page = browser.space.return_value.new_page.return_value
            page.evaluate.return_value = dict(logged_in=True, expected_host=True)
            check_session(browser, name)
            projection = page.evaluate.call_args.args[0]
            for variant, reason in (('signed_in', ''), ('login', 'login'), ('risk', 'risk'), ('redirect', 'expected_host')):
                with self.subTest(platform=name, variant=variant):
                    script = r'''
const variant=VARIANT;
const element={getClientRects:()=>[{}],textContent:'Demo',innerText:'Demo',matches:()=>false};
const document={body:{innerText:'退出登录 职场版'},querySelectorAll:(selector)=>{
 if(selector.startsWith('[role=dialog]')) return variant==='risk'?[{...element,innerText:'安全验证'}]:[];
 if(selector.startsWith('input[type=password]')) return variant==='login'?[element]:[];
 if(selector==='[class^=student-v]')return [];
 return [element];
},querySelector:(selector)=>selector==='.js-nowcoder-header'?{__vue__:{userInfo:{isLogin:true}}}:
 selector==='#app'?{__vue__:{$store:{state:{commonStore:{accountId:'synthetic'}}}}}:null};
const getComputedStyle=()=>({visibility:'visible'});
const location={hostname:variant==='redirect'?'example.invalid':HOST,pathname:'/'};
(async()=>{console.log(JSON.stringify(await PROJECTION));})();
'''.replace('VARIANT', json.dumps(variant)).replace('HOST', json.dumps(spec.session_hosts[0])).replace('PROJECTION', projection)
                    data = json.loads(subprocess.check_output(['node', '-e', script], text=True, timeout=15))
                    self.assertEqual(data['risk'], reason == 'risk')
                    self.assertEqual(data['login'], reason == 'login')
                    self.assertEqual(data['logged_in'], reason != 'login')
                    self.assertEqual(data['expected_host'], reason != 'expected_host')

    def test_public_capability_table_matches_runtime(self):
        from pathlib import Path
        import job_agent
        document = Path(job_agent.__file__).resolve().parents[2]/'docs/platforms/first-use.md'
        for name, spec in SPECS.items():
            row = f"| {name} | {spec.delivery_maturity} | {'required' if spec.collection_requires_login else 'optional'} | {spec.greeting_newline} | {'yes' if spec.greeting_paragraphs else 'no'} |"
            self.assertIn(row, document.read_text())
