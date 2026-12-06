from contextlib import closing
from job_agent.platforms.hr import detail as with_hr, listing_hr
"""只读采集编排；所有页面知识在 pages.py。"""
import random
import time
from job_agent.browser.base import PageTimeout
from job_agent.platforms.boss import pages


from job_agent.platforms.scroll_search import ScrollSearchSession, read_projection


class BossJobSource(ScrollSearchSession):
    platform = 'boss'

    def _read(self, page, projection, ready):
        return read_projection(page, projection, ready, pages.collection_guard)

    def search_steps(self, space, query):
        return (yield from self._scroll_search_steps(space, query, pages))

    def _search_listings(self, page, rows):
        return listing_hr(page, self.platform, rows)

    def detail(self, space, listing):
        if listing.platform != self.platform or pages.job_id(listing.url) != listing.platform_job_id:
            raise ValueError('岗位平台或 ID 不匹配')
        with closing(space.new_page()) as page:
            page.goto(listing.url, wait_ms=15000)
            if hasattr(page,'read_detail'): page.read_detail()
            data = self._read(page, pages.DETAIL_JS, lambda d: bool(d.get('jd')))
            return with_hr(page, self.platform, pages.detail_text(data, listing.platform_job_id))


JobSource = BossJobSource
