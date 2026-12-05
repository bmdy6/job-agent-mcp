"""Bounded, opt-in tab reuse for consecutive infinite-scroll search pages."""
from contextlib import contextmanager
from copy import copy
import random
import time

from job_agent.browser.base import PageTimeout


def read_projection(page, projection, ready, guard):
    # DOM hydration can lag navigation. Poll only reads, never retry navigation.
    deadline = time.monotonic() + 10
    while True:
        data = page.evaluate(projection)
        guard(data)
        if ready(data):
            return data
        if time.monotonic() >= deadline:
            raise PageTimeout('采集页面尚未加载')
        time.sleep(0.5)


class ScrollSearchSession:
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

    @contextmanager
    def search_session(self):
        # Runtime configuration is shared, tab state belongs only to this collection.
        source = copy(self)
        source._scroll_state = {}
        try:
            yield source
        finally:
            source._close_search()

    def _close_search(self):
        state = self._scroll_state
        page = state.pop('page', None)
        state.clear()
        if page is not None:
            page.close()

    def _consecutive(self, query):
        state = getattr(self, '_scroll_state', {})
        return (state.get('key') == (query.keyword, query.city, query.salary_min_k)
                and state.get('number', 0) + 1 == query.page)

    def search_page_cost(self, query):
        return 1 if self._consecutive(query) else query.page

    def _scroll_search_steps(self, space, query, pages):
        url = pages.search_url(query, getattr(self, 'city_codes', None))
        scoped = hasattr(self, '_scroll_state')
        reuse = scoped and self._consecutive(query)
        if scoped and not reuse:
            self._close_search()
        page = self._scroll_state['page'] if reuse else space.new_page()
        if scoped:
            self._scroll_state['page'] = page
        succeeded = False
        try:
            if reuse:
                data = self._read(page, pages.SEARCH_JS, lambda d: d.get('ready') is True)
            else:
                page.goto(url, wait_ms=15000)
                data = self._read(page, pages.SEARCH_JS, lambda d: d.get('ready') is True)
            scrolls = 1 if reuse else query.page - 1
            for index in range(scrolls):
                if data.get('has_more') is False:
                    succeeded = True
                    return []
                previous = len(data.get('rows', []))
                # Reuse's first scroll is the operation already admitted by Collector.
                if not reuse or index:
                    yield
                page.evaluate(pages.SCROLL_JS)
                data = self._read(page, pages.SEARCH_JS,
                    lambda d: d.get('ready') is True and (
                        len(d.get('rows', [])) > previous or d.get('has_more') is False))
            rows = pages.search_rows(data)
            start = (query.page - 1) * pages.PAGE_SIZE
            result = self._search_listings(page, rows[start:start + pages.PAGE_SIZE])
            if scoped:
                self._scroll_state.update(key=(query.keyword, query.city, query.salary_min_k), number=query.page)
            succeeded = True
            return result
        finally:
            if not scoped:
                page.close()
            elif not succeeded:
                self._close_search()
