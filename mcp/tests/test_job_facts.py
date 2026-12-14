import unittest

from job_agent.config import Settings
from job_agent.domain.fit import FitPolicy, check_fit, minimum_years, screen, weekend
from job_agent.domain.job_facts import JobFacts, extract_facts
from job_agent.engine.tiering import evaluate, salary_band
from job_agent.platforms.base import JobListing


class JobFactsTests(unittest.TestCase):
    def test_weekend_evidence_and_fit_tiering_agree(self):
        config = Settings(engine={'fit': {'require_weekends': True}}, tiering={'enabled': True})
        for fields, state, evidence in (
            ({'jd': '双休'}, 'yes', '双休'),
            ({'jd': '周末休息'}, 'yes', '周末休息'),
            ({'jd': '周六与周日休息'}, 'yes', '周六与周日休息'),
            ({'jd': '做五休二'}, 'yes', '做五休二'),
            ({'title': '工程师 做５休２'}, 'yes', '做5休2'),
            ({'tags': ['五险一金', '做5休2']}, 'yes', '做5休2'),
            ({'welfare': '双休'}, 'yes', '双休'),
            ({'welfare': ['大小休'], 'jd': '周末双休'}, 'no', '大小休'),
            ({'title': '工程师 无双休', 'tags': ['做五休二']}, 'no', '无双休'),
            ({'jd': '不保证双休'}, 'no', '不保证双休'),
            ({'jd': '双休调整为做6休1'}, 'no', '做6休1'),
            ({'jd': '五险一金', 'welfare': None, 'tags': [None, '补贴']}, 'unknown', ''),
        ):
            with self.subTest(fields=fields):
                facts = extract_facts(fields)
                self.assertEqual((facts.weekend_status, facts.weekend_evidence), (state, evidence))
                reason = {'yes': None, 'no': 'not_weekends', 'unknown': 'unknown_weekends'}[state]
                self.assertEqual(screen(fields, config.engine), reason)
                self.assertEqual('weekend' in evaluate(fields, config.tiering)['score_breakdown'], state == 'yes')
                if 'tags' not in fields and 'welfare' not in fields:
                    self.assertEqual(weekend(fields.get('title', ''), fields.get('jd', '')), state)
        self.assertIsNone(check_fit({}, config.engine.fit, listing=True))

    def test_salary_floor_and_full_band_preserve_their_rules(self):
        config = Settings(engine={'fit': {'default_min_k': 9}}, tiering={'enabled': True})
        for salary, low, band, part_time, blocker in (
            ('8千-1.2万', 8.0, (8.0, 12.0), False, 'below_floor'),
            ('年薪12-24万', 10.0, (10.0, 20.0), False, None),
            ('8,000-15,000元', 8.0, (8.0, 15.0), False, 'below_floor'),
            ('15-9K', 15.0, None, False, None),
            ('12K·14薪', 12.0, (12.0, 12.0), False, None),
            ('200元/天', None, None, True, 'non_monthly'),
            ('面议', None, None, False, 'unknown_salary'),
        ):
            with self.subTest(salary=salary):
                job = {'salary': salary}
                facts = extract_facts(job)
                self.assertEqual((facts.salary_low_k, facts.salary_band, facts.is_part_time), (low, band, part_time))
                self.assertEqual(salary_band(salary), band)
                self.assertEqual(check_fit(job, config.engine.fit), blocker)
        result = evaluate({'salary': '8千-1.2万'}, config.tiering)
        self.assertTrue(result['salary_in_sweet_spot'])
        self.assertEqual(result['match_points'][0]['evidence'], [8.0, 12.0])

    def test_experience_and_explicit_location_from_listing(self):
        listing = JobListing('boss', 'example', '', 'Example', '工程师', city='上海市·浦东新区', salary='10K',
                             extra={'experience': '3–5年', 'jd': '5年以上开发经验优先', 'welfare': ['双休']})
        self.assertEqual(extract_facts(listing), JobFacts('yes', '双休', (10.0, 10.0), 10.0, False, 3, '上海', '浦东新区'))
        self.assertIsNone(check_fit(listing, FitPolicy(exclude_from_years=5, require_weekends=True)))
        for experience, jd, years in (('3年以内', '', 0), ('3年', '需5年及以上开发经验', 5),
                                       ('1-3年', '需3–5年以上开发经验', 1)):
            with self.subTest(experience=experience, jd=jd):
                self.assertEqual(minimum_years(experience, jd), years)
                self.assertEqual(extract_facts({'experience': experience, 'jd': jd}).min_years, years)
        self.assertEqual(extract_facts({'city': '上海', 'work_district': '徐汇区'}).work_district, '徐汇区')
        self.assertEqual(extract_facts({}), JobFacts('unknown', '', None, None, False, 0, '', ''))
