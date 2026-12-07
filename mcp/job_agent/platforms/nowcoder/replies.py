"""Roster first; read only changed conversations, never mount jobAssistant."""
from contextlib import closing
import logging
from job_agent.browser.base import BrowserError, PageTimeout
from . import pages, messages

ROSTER_JS=messages.roster_js()
log=logging.getLogger(__name__)


def parse_failed(data):
    # Fixed allowlist only: no exception text, IDs, arbitrary keys or message body.
    keys=set()
    items=data.get('data',{}).get('messageList',[]) if isinstance(data,dict) and isinstance(data.get('data'),dict) else []
    if isinstance(items,list):
        for item in items:
            content=item.get('content') if isinstance(item,dict) else None
            if isinstance(content,dict):
                keys.update(k for k in ('textMsg','richTextMsg','msgWithOption','resumeMsg','imageMsg',
                    'interviewInviteMsg','jobCardMsg','systemMsg') if content.get(k) is not None)
    log.warning('platform=nowcoder reason_code=conversation_parse_failed type_keys=%s', ','.join(sorted(keys)) or 'unknown')

class NowcoderReplySource:
    platform='nowcoder'

    def fetch(self,space,*,since=None,cursor=None):
        with closing(space.new_page()) as page:
            page.goto('https://www.nowcoder.com/jobs/school/jobs',wait_ms=15000)
            for attempt in range(2):
                try:
                    state=page.evaluate(pages.READY_GUARD_JS)
                    break
                except BrowserError as exc:
                    if exc.code != 'browser_evaluate_page_operation' or attempt == 1:
                        raise
            pages.guard(state)
            if state.get('logged_in') is not True:
                if state.get('ready') is False:raise PageTimeout('牛客页面未就绪')
                raise pages.LoginRequired('牛客登录未确认')
            first=messages.roster(page.evaluate(ROSTER_JS))
            rows=list(first['datas'])
            for number in range(2,first['totalPage']+1):
                data=messages.roster(page.evaluate(messages.roster_js(number)),number)
                if (data['totalCount'],data['totalPage'])!=(first['totalCount'],first['totalPage']):
                    raise pages.Unverified('牛客会话分页变化；保留游标')
                rows.extend(data['datas'])
            if len(rows)!=first['totalCount']:raise pages.Unverified('牛客会话列表不完整')
            summaries=[]
            for row in rows:
                try:summary=messages.summary(row)
                except Exception:
                    parse_failed(None)
                    if cursor is not None:cursor.record_parse_failure()
                    summary=None
                if summary is None and cursor is not None:cursor.filter_conversation()
                summaries.append(summary)
            ids=[s.conversation_id for s in summaries if s]
            if len(ids)!=len(set(ids)):raise pages.Unverified('牛客会话重复')
            result=[]
            for row,summary in zip(rows,summaries):
                if summary is None:continue
                # A cursor is required: never open every session on an untracked poll.
                if cursor is None:raise pages.Unverified('牛客非空会话监听需要持久化游标')
                if not cursor.select(summary):continue
                previous=cursor.previous.get(summary.conversation_id,{}) if isinstance(cursor.previous,dict) else {}
                buffered=[]
                for number,data in enumerate(messages.history(page,summary.conversation_id,
                        previous_id=previous.get('last_message_id'),since=since)):
                    try:events=messages.events(data,row,since,require_latest=number==0)
                    except Exception:
                        parse_failed(data)
                        cursor.record_parse_failure()
                        items=data.get('data',{}).get('messageList')
                        cursor.record_messages(len(items) if isinstance(items,list) else 0,0)
                        break
                    cursor.record_messages(len(data['data']['messageList']),len(events))
                    buffered.extend(events)
                else:
                    result.extend(buffered)
                    cursor.acknowledge(summary)
            return result

ReplySource=NowcoderReplySource
