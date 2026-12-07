"""Read-only original-site receipt readers shared by the adapter and audit tool.

Following a known application action never requires clicking Apply or Continue
again. A positive application and an exact outgoing greeting are independent.
"""
import logging
import time
from job_agent.browser.base import PageTimeout
from job_agent.platforms.zhilian import pages


log = logging.getLogger(__name__)


def diagnostic(stage):
    # Call sites supply fixed stages only; no source data or message is logged.
    log.info('receipt_diagnostic platform=zhilian receipt_stage=%s', stage,
             extra={'receipt_stage': stage})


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


def current_session(page, job, *, sleep=time.sleep):
    """Bounded current-list lookup by stable job ID, shared with chat sending."""
    for _ in range(32):
        pages.guard(page.evaluate(pages.STATE_JS))
        listing = page.evaluate(pages.LIST_JS)
        pages.guard(listing)
        rows = [r for r in listing.get('rows', []) if r.get('jobNumber') == job['platform_job_id']]
        if len(rows) > 1:
            break
        if len(rows) == 1 and rows[0].get('sessionId'):
            return rows[0]
        sleep(.25)
    diagnostic('greeting_current_list_no_unique_session')
    return None


def read_greeting(space, job, *, clock=time.time, sleep=time.sleep):
    """Fresh submissions wait for visible rows; historical scans are explicit only."""
    from job_agent.platforms.zhilian.protected_review import message_stamp
    stage = 'greeting_list'
    page=space.new_page()
    try:
        page.goto(pages.CHAT_URL,wait_ms=10000)
        pages.guard(page.evaluate(pages.STATE_JS))
        page.wait_for(pages.LIST)
        row = current_session(page, job, sleep=sleep)
        if row is None:
            return False
        stage = 'greeting_selection'
        if page.evaluate(pages.select_existing_session(row)) is not True:
            diagnostic('greeting_selection_unconfirmed')
            return False
        stage = 'greeting_exact_outgoing_message_time'
        confirmed = message_stamp(page,job,row,clock=clock,sleep=sleep) is not None
        if not confirmed:
            diagnostic('greeting_exact_outgoing_message_time_unconfirmed')
        return confirmed
    except PageTimeout:
        diagnostic(stage + '_timeout')
        raise
    finally:
        page.close()
