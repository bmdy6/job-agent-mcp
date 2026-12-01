"""Read-only original-site receipt readers shared by the adapter and audit tool.

Following a known application action never requires clicking Apply or Continue
again. A positive application and an exact outgoing greeting are independent.
"""
import time
from job_agent.platforms.zhilian import pages


def read_application(space, job, *, clock=time.time):
    page=space.new_page()
    try:
        page.goto(pages.APPLICATIONS_URL,wait_ms=15000)
        pages.guard(page.evaluate(pages.STATE_JS))
        page.wait_for(pages.APPLICATION_ROWS)
        pages.guard(page.evaluate(pages.STATE_JS))
        return pages.fresh_application_record(page.evaluate(pages.APPLICATIONS_JS),
            job,job['attempted_at'],clock())
    finally:
        page.close()


def read_greeting(space, job, *, clock=time.time, sleep=time.sleep):
    """Fresh submissions wait for visible rows; historical scans are explicit only."""
    from job_agent.platforms.zhilian.protected_review import message_stamp
    page=space.new_page()
    try:
        page.goto(pages.CHAT_URL,wait_ms=10000)
        pages.guard(page.evaluate(pages.STATE_JS))
        page.wait_for(pages.LIST)
        row = None
        for _ in range(32):
            pages.guard(page.evaluate(pages.STATE_JS))
            listing=page.evaluate(pages.LIST_JS)
            pages.guard(listing)
            rows=[r for r in listing.get('rows',[]) if r.get('jobNumber')==job['platform_job_id']]
            if len(rows)>1:
                return False
            if len(rows)==1 and rows[0].get('sessionId'):
                row=rows[0]
                break
            sleep(.25)
        if row is None or page.evaluate(pages.select_existing_session(row)) is not True:
            return False
        return message_stamp(page,job,row,clock=clock,sleep=sleep) is not None
    finally:
        page.close()
