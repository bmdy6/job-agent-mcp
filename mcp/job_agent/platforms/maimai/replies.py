"""Roster first, cursor-gated GETs only; never click or mount a conversation."""
from contextlib import closing
from job_agent.browser.base import PageTimeout
from . import pages, messages

ROSTER_JS=messages.roster_js()

class MaimaiReplySource:
    platform='maimai'

    def fetch(self,space,*,since=None,cursor=None):
        with closing(space.new_page()) as page:
            page.goto('https://maimai.cn/chat',wait_ms=15000)
            state=page.evaluate(messages.READY_JS)
            pages.guard(state)
            if state.get('login'):raise pages.LoginRequired('脉脉聊天需要登录')
            if not state.get('observed'):
                if not state.get('ready'):raise PageTimeout('脉脉聊天页面未就绪')
                raise pages.Unverified('脉脉聊天会话 API 未观察到')
            rows=[]
            for number in range(20):
                data=messages.roster(page.evaluate(messages.roster_js(number)))
                rows.extend(data['messages'])
                if not data['hasmore']:break
                if not data['messages']:raise pages.Unverified('脉脉会话分页不完整')
            else:raise pages.Unverified('脉脉会话分页超出上限')
            summaries=[messages.summary(row) for row in rows]
            ids=[s.conversation_id for s in summaries if s]
            if len(ids)!=len(set(ids)):raise pages.Unverified('脉脉会话重复')
            result=[]
            for row,summary in zip(rows,summaries):
                if summary is None:continue
                if cursor is None:raise pages.Unverified('脉脉非空会话监听需要持久化游标')
                if not cursor.select(summary):continue
                result.extend(messages.events(page.evaluate(messages.messages_js(summary.conversation_id)),row,since))
                cursor.acknowledge(summary)
            return result

ReplySource=MaimaiReplySource
