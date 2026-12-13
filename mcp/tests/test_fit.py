import unittest
from job_agent.config import Settings
from job_agent.domain.fit import FitPolicy, check_fit


class FitTest(unittest.TestCase):
    def test_rules(self):
        p = FitPolicy(default_min_k=10, min_k_by_area={'本地':8}, max_floor_k=20,
                      exclude_from_years=5, exclude_java_fullstack=True, require_weekends=True)
        job = dict(city='本地园区', salary='8千-1.2万', experience='1-3年', jd='周末双休')
        for changes, reason in [
            ({}, None), ({'experience':'3-5年'}, None), ({'experience':'5-10年'}, 'experience_floor'),
            ({'jd':'周末双休，5年以上开发经验'}, 'experience_floor'),
            ({'jd':'双休，3–5年开发经验'}, None),
            ({'title':'Java 全栈'}, 'java_fullstack'),
            ({'title':'全栈开发（Java/Python任选）'}, None),
            ({'salary':'12-25K'}, None), ({'salary':'21-30K'}, 'above_floor'),
            ({'city':'外地'}, 'below_floor'), ({'salary':'面议'}, 'unknown_salary'),
            ({'jd':'双休改为大小周'}, 'not_weekends'), ({'jd':''}, 'unknown_weekends')]:
            with self.subTest(changes=changes):
                self.assertEqual(check_fit(dict(job, **changes),p),reason)
        self.assertIsNone(check_fit({}, p, listing=True))

    def test_review_is_not_a_delivery_pass(self):
        from job_agent.domain.fit import screen
        cfg = Settings.model_validate({'filters':{'title_include':['Agent'],
            'fit':{'review_jd_terms':['知识库'], 'require_weekends':True}}})
        job = dict(title='软件工程师', jd='搭建知识库')
        self.assertEqual(screen(job, cfg.engine), 'review_role')
        self.assertEqual(screen(dict(job, jd='知识库 单休'), cfg.engine), 'not_weekends')

    def test_shared(self):
        cfg = Settings.model_validate({'filters':{'fit':{'excluded_employers':['例子']}}})
        self.assertEqual(cfg.collect.filters.fit, cfg.engine.fit)
        self.assertEqual(check_fit({'company':'例子技术'}, cfg.engine.fit), 'excluded_employer')

    def test_replay_and_recheck(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from job_agent.engine.models import Job
        from job_agent.store.delivery import SQLiteDeliveryStore
        from job_agent.service.fit_replay import compare
        from job_agent.service.deliver import preview
        with TemporaryDirectory() as home, SQLiteDeliveryStore(Path(home)/'test.db') as store:
            cfg = Settings(engine={'platforms': {'boss': {'enabled': True, 'greeting_max_length': 100, 'greeting':'你好'}}})
            policy = FitPolicy(require_weekends=True)
            identity = dict(platform='boss', platform_job_id='one')
            url = 'https://example.test/1'
            jid = store.upsert_job(**identity, url=url, title='AI', company='example', salary='10K')
            changes = store.connection.total_changes
            result, = compare(store, cfg, policy)
            self.assertIsNone(result['before'])
            self.assertEqual(result['after'], 'unknown_weekends')
            self.assertIsNone(result['match_score'])
            self.assertEqual(store.connection.total_changes, changes)
            cfg.engine.fit = policy
            self.assertFalse(store.daily_candidates(cfg.engine, cutoff=jid))
            with self.assertRaisesRegex(ValueError, 'fit policy'):
                preview(store, cfg, job_ids=[jid])
            store.upsert_job(**identity, jd='双休')
            data = cfg.engine.model_dump()
            batch = store.create_batch([Job('boss','one',url)], {'boss':'你好'}, '', data)
            store.upsert_job(**identity, jd='大小周')
            with self.assertRaisesRegex(ValueError, 'fit policy'):
                store.confirm_batch(batch, config=data)
            self.assertEqual(store.get_batch(batch)['status'], 'pending')

    def test_city_guard(self):
        p = FitPolicy(allowed_cities=['杭州'])
        for city in ('杭州', '杭州市', '杭州·西湖区', '杭州-城区', '杭州 上城'):
            self.assertIsNone(check_fit(dict(city=city), p))
        for job in [dict(city=''), dict(city='上海', company='杭州公司'),
                    dict(city='杭州路'), dict(city='杭州/上海'), dict(city='杭州', title='开发 (base 北京)'),
                    dict(city='杭州', jd='工作地点：上海')]:
            self.assertTrue(check_fit(job,p))
            self.assertTrue(check_fit(job,p,listing=True))
