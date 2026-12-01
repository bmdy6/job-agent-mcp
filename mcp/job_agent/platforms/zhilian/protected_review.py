"""Bounded visible history reads; no application, text input or send control."""
import time
from job_agent.platforms.zhilian import pages

SCROLL = '''(value) => {
 const item=document.querySelector('.im-session-item');
 let e=item?.parentElement;
 while(e&&!(e.scrollHeight>e.clientHeight+5&&e.clientHeight>0))e=e.parentElement;
 if(!e)return {unavailable:true};
 if(value===true)e.scrollTop=0;
 else if(typeof value==='number')e.scrollTop=value;
 else e.scrollTop+=Math.max(1,e.clientHeight*.8);
 return {end:e.scrollTop+e.clientHeight>=e.scrollHeight-2,position:e.scrollTop};
}'''


def find_session(page, job_id, *, sleep=time.sleep):
    state = page.evaluate('() => (' + SCROLL + ')(true)')
    seen = {}
    end_reads = 0
    complete = False
    for _ in range(30):
        sleep(.25)
        pages.guard(page.evaluate(pages.STATE_JS))
        data = page.evaluate(pages.LIST_JS)
        pages.guard(data)
        for row in data.get('rows', []):
            if row.get('jobNumber') == job_id and row.get('sessionId'):
                seen[row['sessionId']] = (row, state.get('position', 0))
        if len(seen) > 1:
            return None
        if state.get('unavailable'):
            # No pagination is possible, but a loaded exact session is readable.
            return next(iter(seen.values()))[0] if len(seen) == 1 else None
        end_reads = end_reads + 1 if state.get('end') else 0
        if end_reads >= 3:
            complete = True
            break
        state = page.evaluate('() => (' + SCROLL + ')(false)')
    if not complete or len(seen) != 1:
        return None
    row, position = next(iter(seen.values()))
    page.evaluate('() => (' + SCROLL + ')(' + str(position) + ')')
    sleep(.25)
    pages.guard(page.evaluate(pages.STATE_JS))
    return row


def read_greeting_stamp(browser, name, job, *, clock=time.time, sleep=time.sleep):
    page = browser.space(name).new_page()
    try:
        page.goto(pages.CHAT_URL, wait_ms=12000)
        pages.guard(page.evaluate(pages.STATE_JS))
        page.wait_for(pages.LIST)
        row = find_session(page, job['platform_job_id'], sleep=sleep)
        if row is None or page.evaluate(pages.select_existing_session(row)) is not True:
            return None
        return message_stamp(page, job, row, clock=clock, sleep=sleep)
    finally:
        page.close()


def message_stamp(page, job, row, *, clock=time.time, sleep=time.sleep):
    """Wait only for the exact existing session's receipt; never repeat selection."""
    for _ in range(32):
        pages.guard(page.evaluate(pages.STATE_JS))
        data = page.evaluate(pages.MESSAGES_JS)
        ceiling = min(clock(), job['attempted_at'] + 600)
        if pages.fresh_greeting_receipt(data, job, row['sessionId'], ceiling):
            matches = {m['msg']['idServer']: pages.epoch(m['msg'].get('time'))
                       for m in data.get('messages', [])
                       if pages.fresh_greeting_receipt({'messages': [m]}, job, row['sessionId'], ceiling)}
            return min(matches.values())
        sleep(.25)
    return None
