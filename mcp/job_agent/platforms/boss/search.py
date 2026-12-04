from job_agent.platforms.hr import detail as with_hr, listing_hr
"""只读采集编排；所有页面知识在 pages.py。"""
import random
import time
from job_agent.browser.base import PageTimeout
from job_agent.platforms.boss import pages


from job_agent.platforms.scroll_search import ScrollSearchSession


class BossJobSource(ScrollSearchSession):
    platform = 'boss'

    def _read(self, page, projection, ready):
        # DOM hydration can lag navigation. Poll only reads, never retry navigation.
        deadline = time.monotonic() + 10
        while True:
            data = page.evaluate(projection)
            pages.collection_guard(data)
            if ready(data):
                return data
            if time.monotonic() >= deadline:
                raise PageTimeout('采集页面尚未加载')
            time.sleep(0.5)

    def search(self, space, query):
        steps=self.search_steps(space,query)
        try:
            while True:
                try: next(steps)
                except StopIteration as done: return done.value
                before=getattr(self,'before_operation',None)
                if before: before()
                else: time.sleep(random.uniform(*getattr(self,'interval_seconds',(8,15))))
        finally:
            steps.close()

    def search_steps(self, space, query):
        return (yield from self._scroll_search_steps(space, query, pages))

    def _search_listings(self, page, rows):
        return listing_hr(page, self.platform, rows)

    def detail(self, space, listing):
        if listing.platform != self.platform or pages.job_id(listing.url) != listing.platform_job_id:
            raise ValueError('岗位平台或 ID 不匹配')
        page = space.new_page()
        try:
            page.goto(listing.url, wait_ms=15000)
            if hasattr(page,'read_detail'): page.read_detail()
            data = self._read(page, pages.DETAIL_JS, lambda d: bool(d.get('jd')))
            return with_hr(page, self.platform, pages.detail_text(data, listing.platform_job_id))
        finally:
            page.close()


JobSource = BossJobSource
