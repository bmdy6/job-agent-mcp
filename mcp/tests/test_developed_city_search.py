"""Offline URL contracts for the nine supported developed-region cities."""
import unittest
from urllib.parse import parse_qs, urlsplit

from job_agent.config.collect import DEFAULT_CITY_CODES
from job_agent.platforms.base import SearchQuery
from job_agent.platforms.boss import pages as boss
from job_agent.platforms.zhilian import pages as zhilian
from job_agent.platforms.job51 import pages as job51
from job_agent.platforms.liepin import pages as liepin
from job_agent.platforms.nowcoder import pages as nowcoder
from job_agent.platforms.maimai import pages as maimai


# Standard city identifiers, also recorded in config/collect.py. Keep these
# expectations independent of the implementation so a wrong code cannot pass.
CITIES = ('苏州', '上海', '杭州', '南京', '无锡', '合肥', '深圳', '北京', '广州')
CODED_PLATFORMS = (
    ('boss', boss, 'https://www.zhipin.com/web/geek/jobs', 'city', 'query',
     ('101190400', '101020100', '101210100', '101190100', '101190200',
      '101220100', '101280600', '101010100', '101280100')),
    ('zhilian', zhilian, 'https://www.zhaopin.com/jobs/', 'jl', 'kw',
     ('639', '538', '653', '635', '636', '664', '765', '530', '763')),
    ('51job', job51, 'https://we.51job.com/pc/search', 'jobArea', 'keyword',
     ('070300', '020000', '080200', '070200', '070400', '150200',
      '040000', '010000', '030200')),
    ('liepin', liepin, 'https://www.liepin.com/zhaopin/', 'dqs', 'key',
     ('060080', '020', '070020', '060020', '060100', '080020',
      '050090', '010', '050020')),
)


class DevelopedCitySearchTests(unittest.TestCase):
    def test_coded_search_urls_for_all_cities(self):
        keyword = 'AI应用开发 & Agent+LLM'
        for platform, pages, base, city_param, keyword_param, codes in CODED_PLATFORMS:
            for city, code in zip(CITIES, codes):
                for suffix in ('', '市'):
                    for page in (1, 2):
                        with self.subTest(platform=platform, city=city + suffix, page=page):
                            query = SearchQuery(keyword, city + suffix, page=page)
                            url = urlsplit(pages.search_url(query))
                            self.assertEqual(url._replace(query='').geturl(), base)
                            expected = {city_param: [code], keyword_param: [keyword]}
                            if platform == '51job':
                                expected['pageNum'] = [str(page)]
                            elif platform == 'liepin':
                                expected['currentPage'] = [str(page - 1)]
                            self.assertEqual(parse_qs(url.query), expected)

    def test_collection_defaults_match_standard_codes(self):
        for platform, _, _, _, _, codes in CODED_PLATFORMS:
            for city, code in zip(CITIES, codes):
                with self.subTest(platform=platform, city=city):
                    self.assertEqual(DEFAULT_CITY_CODES[platform][city], code)

    def test_city_code_overrides_preserve_other_defaults(self):
        for platform, pages, _, city_param, _, codes in CODED_PLATFORMS:
            overrides = {'北京': 'custom-code'}
            for city, code in zip(CITIES, codes):
                with self.subTest(platform=platform, city=city):
                    url = pages.search_url(SearchQuery('AI', city), overrides)
                    self.assertEqual(parse_qs(urlsplit(url).query)[city_param],
                                     ['custom-code' if city == '北京' else code])

    def test_nowcoder_uses_city_names(self):
        for city in CITIES:
            with self.subTest(city=city):
                url = urlsplit(nowcoder.search_url(SearchQuery('AI应用开发', city)))
                self.assertEqual(url._replace(query='').geturl(),
                                 'https://www.nowcoder.com/jobs/school/jobs')
                self.assertEqual(parse_qs(url.query),
                                 {'city': [city], 'search': ['AI应用开发']})

    def test_maimai_uses_city_directory_with_local_keyword_filtering(self):
        for city in CITIES:
            for page in (1, 2):
                with self.subTest(city=city, page=page):
                    url = urlsplit(maimai.search_url(SearchQuery('AI应用开发', city, page=page)))
                    self.assertEqual(url._replace(query='').geturl(),
                                     'https://maimai.cn/n/platform/job-list')
                    self.assertEqual(parse_qs(url.query), {'city': [city], 'page': [str(page)]})
