"""Shared collection and daily delivery eligibility contracts."""
import tempfile
import unittest
from pathlib import Path
from job_agent.collect.filters import filter_reasons, salary_lower_k
from job_agent.config.collect import Filters
from job_agent.config.engine import EngineSettings
from job_agent.engine.job_ranking import rank_jobs
from job_agent.platforms.base import JobListing
from job_agent.store import SQLiteDeliveryStore

RULES = dict(title_include=['AI应用', 'Agent', '智能体', '大模型', 'LLM', 'AI全栈',
                           'AIGC', 'RAG', 'Prompt', 'AI工程', 'AI开发'],
             title_exclude=['2027届', '兼职', '游戏'], salary_min_k=8)
NEGATIVE = [
    ('行政8k双休', '8k', '', 'role_not_matched'),
    ('人事行政经理', '10k', '', 'role_not_matched'),
    ('AI开发工程师-2027届', '10k', '', 'title_excluded'),
    ('兼职程序员（AI智能体开发）', '100-140元/时', '', 'part_time_salary'),
    ('Java工程师', '15k', '使用LLM', 'role_not_matched'),
    ('PLM/PDM系统开发工程师', '15k', '', 'role_not_matched'),
    ('AI游戏开发工程师', '15k', '', 'title_excluded'),
    ('软件工程师', '4000-8000元', '', 'salary_below_min'),
]
POSITIVE = [
    ('AI Agent 开发工程师', '1-2万', ''),
    ('大模型应用开发工程师', '1.5-2.5万', ''),
    ('AI全栈开发工程师', '1.5-2.5万', ''),
    ('Python后端开发工程师', '10k', '负责AI/LLM应用'),
]


class EligibilityGateTest(unittest.TestCase):
    def test_shared_rules(self):
        from job_agent.domain.eligibility import eligibility_reasons
        for title, salary, jd, *expected in NEGATIVE + POSITIVE:
            with self.subTest(title=title):
                job = dict(title=title, salary=salary, jd=jd)
                reasons = eligibility_reasons(job, **RULES)
                self.assertEqual(reasons[:1], expected)
                listing = JobListing('boss', '1', 'https://example.test/1', '甲', title,
                                     salary=salary, extra={'jd': jd})
                self.assertEqual(filter_reasons(listing, Filters(**RULES)), reasons)

    def test_salary_and_compatibility(self):
        from job_agent.domain.eligibility import eligibility_reasons, is_part_time_salary, matches_target_role
        for salary in ('100元/时', '100元/小时', '300元/天', '时薪100元', '日薪300元'):
            self.assertTrue(is_part_time_salary(salary))
            self.assertIsNone(salary_lower_k(salary))
            self.assertEqual(eligibility_reasons({'salary': salary}), [])
        self.assertEqual(salary_lower_k('4000-8000元'), 4)
        self.assertEqual(salary_lower_k('1.5-2.5万'), 15)
        self.assertTrue(matches_target_role('Java工程师'))
        self.assertTrue(matches_target_role('Python开发工程师', include_keywords=['Python开发']))
        self.assertFalse(matches_target_role('Python开发工程师', include_keywords=RULES['title_include']))
        self.assertTrue(matches_target_role('Python后端开发工程师', '负责AI应用', ['AI开发']))
        self.assertTrue(matches_target_role('Python开发工程师 AI', include_keywords=['AI应用']))
        self.assertFalse(matches_target_role('Python开发工程师', '使用Java', ['Java']))
        self.assertFalse(matches_target_role('Storage工程师', include_keywords=RULES['title_include']))
        self.assertFalse(matches_target_role('AI游戏开发工程师', include_keywords=RULES['title_include']))
        for keyword in RULES['title_include']:
            with self.subTest(keyword=keyword):
                self.assertTrue(matches_target_role(keyword.lower() + ' 开发工程师',
                                                    include_keywords=[keyword]))
        self.assertEqual(eligibility_reasons(dict(title='Java', company='ABC', salary='4k'),
            **(RULES | dict(title_exclude=['java'])), company_exclude=['abc'], blocked_companies=['ABC']),
            ['salary_below_min', 'title_excluded', 'role_not_matched', 'company_excluded', 'company_blocked'])

    def test_yaml_config_and_defaults(self):
        import yaml
        from job_agent.config import Settings
        config = Settings.model_validate(yaml.safe_load("""
collect:
  filters:
    title_include: [Agent, AI应用]
engine:
  title_include: [Agent, AI应用]
  salary_min_k: 8
  city_priority: [苏州, 上海]
"""))
        self.assertEqual(config.collect.filters.title_include, config.engine.title_include)
        self.assertEqual(config.engine.salary_min_k, 8)
        self.assertEqual(config.engine.city_priority, ['苏州', '上海'])
        self.assertEqual(Settings().collect.filters.title_include, [])
        self.assertEqual(Settings().engine.title_include, [])
        self.assertEqual(Settings().engine.city_priority, [])
        self.assertIsNone(Settings().engine.salary_min_k)

    def test_city_rank(self):
        from job_agent.domain.eligibility import city_priority_rank
        self.assertEqual(city_priority_rank('苏州市·工业园区', ['苏州']), 0)
        self.assertEqual(city_priority_rank('广州', ['苏州']), 1)
        self.assertEqual(city_priority_rank('苏州', []), 1)
        cities = ['广州', '西安', '廊坊', '苏州', '上海', '杭州']
        rows = [dict(id=i, city=city, hr_activity='now' if i < 3 else 'today') for i, city in enumerate(cities)]
        settings = EngineSettings(city_priority=['苏州', '上海', '杭州'])
        self.assertEqual([row['city'] for row in rank_jobs(rows, settings)], cities[3:] + cities[:3])
        self.assertEqual([row['city'] for row in rank_jobs(rows, EngineSettings())], cities)

    def test_daily_pool_rechecks_existing_jobs(self):
        settings = EngineSettings(**RULES, company_exclude=['blocked'], city_priority=['苏州'],
            platforms={'boss': dict(enabled=True, greeting_max_length=10, daily_limit=30)})
        with tempfile.TemporaryDirectory() as tmp, SQLiteDeliveryStore(Path(tmp)/'jobs.sqlite3') as store:
            for i, (title, salary, jd, *_) in enumerate(NEGATIVE + POSITIVE):
                store.upsert_job(platform='boss', platform_job_id=str(i), url=f'https://example.test/{i}',
                                 title=title, salary=salary, jd=jd, company=f'甲{i}', city='苏州')
            store.upsert_job(platform='boss', platform_job_id='blocked', url='https://example.test/blocked',
                             title=POSITIVE[0][0], salary='10k', company='Blocked Ltd')
            selected = store.daily_candidates(settings, cutoff=100, clock=1800000000)
            self.assertEqual([row['title'] for row in selected], [row[0] for row in POSITIVE])
