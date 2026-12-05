"""Read public city directory pages; keyword filtering is local and incomplete."""
from contextlib import closing
from job_agent.platforms.maimai import pages

class MaimaiJobSource:
    platform='maimai'

    @staticmethod
    def search_page_cost(query):return 1

    def search(self,space,query):
        url=pages.search_url(query)
        with closing(space.new_page()) as page:
            page.goto(url,wait_ms=15000)
            pages.guard(page.evaluate(pages.GUARD_JS))
            page.wait_for('[data-testid="website-job-card"], [aria-label="招聘职位"]')
            pages.guard(page.evaluate(pages.GUARD_JS))
            data=page.evaluate(pages.SEARCH_JS)
            rows=pages.parse_search(data,query)
            self.skipped_rows=len(data['items'])-len(rows)
            return rows

    def detail(self,space,listing):
        if listing.platform!=self.platform:raise ValueError('岗位平台不匹配')
        url=pages.clean_job_url(listing.url)
        with closing(space.new_page()) as page:
            page.goto(url,wait_ms=15000)
            pages.guard(page.evaluate(pages.GUARD_JS))
            page.wait_for('h1')
            return pages.parse_detail(page.evaluate(pages.DETAIL_JS),listing)

JobSource=MaimaiJobSource
