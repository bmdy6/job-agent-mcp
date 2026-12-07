"""One chat send after an official application receipt; never clicks Apply."""
from urllib.parse import urlsplit
from job_agent.platforms.greeting import same_text
from job_agent.platforms.zhilian import pages, receipt_reader


def send(space, job):
    page = space.new_page()
    try:
        page.goto(pages.CHAT_URL, wait_ms=10000)
        pages.guard(page.evaluate(pages.STATE_JS))
        page.wait_for(pages.LIST)
        row = receipt_reader.current_session(page, job)
        if row is None or page.evaluate(pages.select_existing_session(row)) is not True:
            raise pages.PlatformStateError('未唯一定位目标岗位会话；不发送')
        page.wait_for(pages.INPUT)

        def observe():
            current = urlsplit(page.url())
            if current.scheme != 'https' or current.hostname != 'i.zhaopin.com' or current.path != '/im':
                raise pages.PlatformStateError('聊天页跳转；不发送')
            pages.guard(page.evaluate(pages.STATE_JS))
            composer = page.evaluate(pages.COMPOSER_JS)
            if not pages.matching_composer(composer, job, row):
                raise pages.PlatformStateError('聊天身份或输入框未核验；不发送')
            data = page.evaluate(pages.MESSAGES_JS)
            pages.guard(data)
            if not isinstance(data.get('messages'), list):
                raise pages.PlatformStateError('聊天消息不可读；不发送')
            # A platform default or an earlier uncertain send may already contain
            # this exact text. Never send again, even while its receipt is pending.
            existing = any(r.get('session', {}).get('sessionId') == row['sessionId']
                and r.get('session', {}).get('jobNumber') == job['platform_job_id']
                and r.get('msg', {}).get('fromMe') is True
                and same_text(r['msg'].get('body') or r['msg'].get('content'), job['greeting'])
                for r in data['messages'])
            return composer, existing

        composer, existing = observe()
        if existing:
            return
        if composer.get('value') != '':
            raise pages.PlatformStateError('聊天输入框已有草稿；不覆盖')
        greeting = job['greeting']
        if '\n' in greeting:
            page.fill(pages.INPUT, greeting, newline=pages.CHAT_NEWLINE)
        else:
            page.fill(pages.INPUT, greeting)
        composer, existing = observe()
        if existing:
            return
        if composer.get('value') != greeting:
            raise pages.PlatformStateError('聊天框全文读回不一致；不发送')
        page.press('Enter')
    finally:
        page.close()
