"""Layered configuration uses isolated YAML fixtures, never the runtime home."""
import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml
from job_agent.config import Settings, load_config
from job_agent.config.collect import CollectSettings


class LayeredConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, JOB_AGENT_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def save(self, data, name='config.yaml'):
        path = self.home / name
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding='utf-8')
        return path

    def test_city_defaults_and_overrides(self):
        from job_agent.config.collect import DEFAULT_CITY_CODES
        cities = set('全国 上海 北京 深圳 广州 杭州 苏州 南京 无锡 合肥 成都 武汉'.split())
        for platform in ('boss', 'zhilian', '51job', 'liepin'):
            self.assertTrue(cities <= DEFAULT_CITY_CODES[platform].keys())
            for data in ({}, {'platforms': {platform: {}}},
                         {'platforms': {platform: {'city_codes': {}}}}):
                cfg = CollectSettings.model_validate(data)
                self.assertEqual(cfg.platforms[platform].city_codes, DEFAULT_CITY_CODES[platform])
            cfg = CollectSettings(platforms={platform: {'city_codes': {'上海': 'custom', '新城': 'new'}}})
            self.assertEqual(cfg.platforms[platform].city_codes['上海'], 'custom')
            self.assertEqual(cfg.platforms[platform].city_codes['新城'], 'new')
            self.assertIn('北京', cfg.platforms[platform].city_codes)
        self.assertEqual(CollectSettings().platforms['liepin'].city_codes['苏州'], '060080')
        self.assertEqual(CollectSettings().platforms['51job'].city_codes['杭州'], '080200')

    def test_unified_filters_and_explicit_empty_precedence(self):
        data = {'filters': {'keywords': ['Python'], 'cities': ['上海'], 'salary_min_k': 12,
                           'salary_floor_max_k': 30, 'title_include': ['开发'], 'title_exclude': ['实习'],
                           'company_exclude': ['外包'], 'jd_exclude': ['驻场'], 'jd_exclude_ignore': ['非驻场']},
                'collect': {'cities': [], 'filters': {'title_exclude': []}},
                'engine': {'salary_min_k': None, 'company_exclude': []}}
        original = copy.deepcopy(data)
        cfg = Settings.model_validate(data)
        self.assertEqual(data, original)
        self.assertEqual(cfg.collect.keywords, ['Python'])
        self.assertEqual(cfg.collect.cities, [])
        self.assertEqual(cfg.collect.filters.salary_min_k, 12)
        self.assertEqual(cfg.collect.filters.title_exclude, [])
        self.assertEqual(cfg.engine.title_exclude, ['实习'])
        self.assertEqual(cfg.engine.jd_exclude_ignore, ['非驻场'])
        self.assertEqual(cfg.engine.salary_floor_max_k, 30)
        self.assertIsNone(cfg.engine.salary_min_k)
        self.assertEqual(cfg.engine.company_exclude, [])

    def test_greeting_schedule_platforms_and_precedence(self):
        cfg = Settings.model_validate({
            'greeting': {'default': '你好', 'short': '嗨', 'prepend_hr_name': True},
            'schedule': {'daily_enabled': True, 'deliver_enabled': True, 'collect_enabled': False,
                         'continuous': True, 'weekend_daily_limit': 2, 'day_limits': {'sat': 1}},
            'platforms': {'boss': {'enabled': True, 'daily_limit': 3, 'greeting': 'hi',
                                  'rate': {'hourly_limit': 4}, 'keywords': ['AI'],
                                  'daily_page_limit': 5, 'city_codes': {'上海': 'custom'}},
                          '51job': {'enabled': False, 'attachment_name': 'resume'},
                          'nowcoder': {'enabled': False, 'keywords': ['Python']}},
            'engine': {
                'default_greeting': '您好', 'platforms': {'boss': {
                    'enabled': False, 'greeting_max_length': 10, 'rate': {'hourly_limit': 2}}}},
            'collect': {'platforms': {'boss': {'enabled': False, 'daily_page_limit': 1}}},
            'daily': {'enabled': False}})
        self.assertEqual(cfg.engine.default_greeting, '您好')
        self.assertEqual(cfg.engine.short_greeting, '嗨')
        self.assertTrue(cfg.engine.prepend_hr_name)
        self.assertFalse(cfg.daily.enabled)
        self.assertTrue(cfg.daily.deliver_enabled)
        self.assertFalse(cfg.daily.collect_enabled)
        self.assertTrue(cfg.daily.continuous)
        self.assertEqual(cfg.engine.day_limits, {'sat': 1})
        self.assertEqual(cfg.engine.weekend_daily_limit, 2)
        self.assertFalse(cfg.engine.platforms['boss'].enabled)
        self.assertFalse(cfg.collect.platforms['boss'].enabled)
        self.assertEqual(cfg.engine.platforms['boss'].rate.hourly_limit, 2)
        self.assertEqual(cfg.engine.platforms['boss'].daily_limit, 3)
        self.assertEqual(cfg.collect.platforms['boss'].daily_page_limit, 1)
        self.assertEqual(cfg.collect.platforms['boss'].keywords, ['AI'])
        self.assertEqual(cfg.engine.platforms['51job'].attachment_name, 'resume')
        self.assertEqual(cfg.collect.platforms['nowcoder'].rate.hourly_limit, 2)
        with self.assertRaises(ValueError):
            Settings.model_validate({'platforms': {'boss': {'enabled': True}}})

    def test_override_deep_merge_before_expansion_and_custom_path(self):
        base = {'filters': {'keywords': ['old'], 'title_exclude': ['old']},
                'platforms': {'boss': {'daily_limit': 5, 'rate': {'hourly_limit': 4}}},
                'engine': {'salary_min_k': 9}}
        path = self.save(base, 'custom.yaml')
        before = path.read_bytes()
        self.save({'filters': {'keywords': ['new'], 'salary_min_k': 12},
                   'platforms': {'boss': {'rate': {'hourly_limit': 1}}}}, 'config.override.yaml')
        cfg = load_config(path)
        self.assertEqual(cfg.collect.keywords, ['new'])
        self.assertEqual(cfg.collect.filters.title_exclude, ['old'])
        self.assertEqual(cfg.collect.filters.salary_min_k, 12)
        self.assertEqual(cfg.engine.salary_min_k, 9)
        self.assertEqual(cfg.engine.platforms['boss'].daily_limit, 5)
        self.assertEqual(cfg.engine.platforms['boss'].rate.hourly_limit, 1)
        self.assertEqual(path.read_bytes(), before)
        self.save(base)
        self.assertEqual(load_config().collect.keywords, ['new'])

    def test_legacy_flat_lists_anchors_and_daily_extension(self):
        path = self.home / 'config.yaml'
        path.write_text('platforms: []\ncities: []\ndirections: []\ncollect:\n  filters:\n    title_exclude: &excluded [实习]\nengine:\n  title_exclude: *excluded\n')
        self.save({'daily': {'enabled': True}, 'engine': {'cooldown': {'days': 4}}}, 'daily.yaml')
        cfg = load_config()
        self.assertEqual(cfg.platforms, [])
        self.assertEqual(cfg.cities, [])
        self.assertEqual(cfg.collect.filters.title_exclude, cfg.engine.title_exclude)
        self.assertTrue(cfg.daily.enabled)
        self.assertEqual(cfg.engine.cooldown.days, 4)

    def test_example_loads(self):
        path = Path(__file__).resolve().parents[2] / 'config.example.yaml'
        cfg = load_config(path)
        self.assertTrue(cfg.engine.dry_run)
        self.assertFalse(cfg.engine.live_send_enabled)
        self.assertTrue(all(not p.enabled for p in cfg.engine.platforms.values()))
        self.assertEqual(cfg.engine.platforms['zhilian'].greeting_mode, 'platform_default')
        self.assertEqual(cfg.engine.platforms['51job'].greeting_mode, 'none')

    def test_invalid_shorthand_and_override_fail(self):
        for data in ({'filters': {'typo': 1}}, {'greeting': []}, {'schedule': {'typo': True}},
                     {'platforms': {'boss': {'typo': 1}}}, {'platforms': {'unknown': {}}}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                Settings.model_validate(data)
        self.save({})
        (self.home / 'config.override.yaml').write_text('[invalid]')
        with self.assertRaises(ValueError):
            load_config()

    def test_defaults_are_independent_and_match_platform_reference_codes(self):
        from job_agent.platforms.boss.pages import CITY_CODES as boss
        from job_agent.platforms.zhilian.pages import CITY_CODES as zhilian
        from job_agent.platforms.job51.pages import CITY_CODES as job51
        from job_agent.platforms.liepin.pages import CITY_CODES as liepin
        cfg = CollectSettings()
        for platform, codes in [('boss', boss), ('zhilian', zhilian), ('51job', job51), ('liepin', liepin)]:
            for city, code in codes.items():
                self.assertEqual(cfg.platforms[platform].city_codes[city], code)
        cfg.platforms['boss'].city_codes['上海'] = 'changed'
        self.assertEqual(CollectSettings().platforms['boss'].city_codes['上海'], '101020100')

    def test_custom_path_ignores_runtime_home_and_missing_files_use_defaults(self):
        with tempfile.TemporaryDirectory() as other:
            self.save({'mode': 'practice'}, 'config.override.yaml')
            cfg = load_config(Path(other) / 'config.yaml')
            self.assertEqual(cfg.mode, 'job')
            self.assertEqual(cfg.engine.model_dump(), Settings().engine.model_dump())

    def test_monitor_sees_layer_three_canonical_settings(self):
        from job_agent.monitor.config import load_settings
        self.save({'platforms': {'boss': {'daily_limit': 5, 'rate': {'hourly_limit': 4}}}})
        self.save({'platforms': {'boss': {'rate': {'hourly_limit': 1}}}}, 'config.override.yaml')
        full, monitor = load_config(), load_settings()[0]
        self.assertEqual(full.engine.platforms['boss'].rate, monitor.engine.platforms['boss'].rate)
        self.assertEqual(monitor.engine.platforms['boss'].daily_limit, 5)
