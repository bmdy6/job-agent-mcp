"""Recruitment API contracts from official notice bundle; populated fixtures synthetic."""
import math
import re
from html import unescape
from job_agent.platforms.base import ConversationSummary, ReplyEvent
from . import pages, flow


def roster_js(page=1):
    return r'''async () => { /* nowcoder.roster */
 const r=await fetch('/np-api/u/msg/get-conversations',{method:'POST',
 headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'page=PAGE&pageSize=15'});
 const d=await r.json();return {status:r.status,...d};
}'''.replace('PAGE',str(page))


def roster(data,page=1):
    d=flow.read_api(data)
    if (not isinstance(d,dict) or not isinstance(d.get('datas'),list)
        or type(d.get('totalPage')) is not int or not 0<=d['totalPage']<=20
        or type(d.get('totalCount')) is not int or d['totalCount']<0
        or d.get('currentPage',page)!=page):raise pages.Unverified('牛客会话分页结构不可读')
    if len(d['datas'])>15 or (d['datas'] and (d['totalPage']<1 or d['totalCount']<len(d['datas']))):
        raise pages.Unverified('牛客会话分页数量不一致')
    if not d['datas'] and (d['totalCount']!=0 or d['totalPage']!=0):
        raise pages.Unverified('牛客会话分页不完整')
    return d


def summary(row):
    if not isinstance(row,dict):raise pages.Unverified('牛客会话结构不可读')
    # Recommendation pseudo-conversations have no recruitment message identity.
    if row.get('apiJobAssistantMsgJumpUrl'):return None
    latest=row.get('latestMsg')
    if (not flow.identifier(row.get('id')) or not flow.identifier(row.get('jobId'))
        or not isinstance(latest,dict) or not flow.identifier(latest.get('id'))
        or type(row.get('unreadCount')) is not int or row['unreadCount']<0):
        raise pages.Unverified('牛客会话稳定 ID、岗位或未读数缺失')
    stamp=latest.get('createTime')
    if type(stamp) not in (int,float) or not math.isfinite(stamp) or stamp<=0:
        raise pages.Unverified('牛客会话时间缺失')
    return ConversationSummary(str(row['id']),str(latest['id']),row['unreadCount'],stamp/1000)


def messages_js(conversation_id, pre_id=0):
    if not flow.identifier(conversation_id):raise ValueError('Invalid conversation ID')
    if not (type(pre_id) is int and pre_id==0 or flow.identifier(pre_id)):raise ValueError('Invalid message cursor')
    return r'''async () => { /* nowcoder.messages */
 const r=await fetch('/np-api/u/msg/common/get-message-list',{method:'POST',
 headers:{'Content-Type':'application/x-www-form-urlencoded'},
 body:'conversationId=CID&pageSize=20&preId=PRE'});
 const d=await r.json();
 const uid=document.querySelector('.js-nowcoder-header')?.__vue__?.userInfo?.userId;
 return {status:r.status,...d,owner_id:uid,conversation_id:'CID'};
}'''.replace('CID',str(conversation_id)).replace('PRE',str(pre_id))


def history(page, conversation_id, *, previous_id=None, since=None):
    """Yield bounded older pages; the caller validates each page before advancing."""
    before=0
    for _ in range(5):
        data=page.evaluate(messages_js(conversation_id,before))
        payload=flow.read_api(data)  # API-wide failures must not be isolated as parse errors.
        yield data
        items=payload['messageList']
        if (len(items)<20 or any(str(m['id'])==previous_id for m in items)
                or (previous_id is None and since is not None and any(m['createTime']/1000<=since for m in items))):return
        oldest=min(int(m['id']) for m in items)
        if before and oldest>=before:raise pages.Unverified('牛客消息分页未向后推进；保留游标')
        before=oldest
    raise pages.Unverified('牛客消息分页超出安全上限；保留游标')


def _extract_body(content):
    if isinstance(content,str):return content
    if isinstance(content,dict):
        text=content.get('textMsg')
        if isinstance(text,dict) and isinstance(text.get('text'),str):return text['text']
        for key in ('richTextMsg','msgWithOption'):
            value=content.get(key)
            if isinstance(value,dict):
                for field in ('text','content'):
                    if isinstance(value.get(field),str):
                        value=re.sub(r'<(?:br\s*/?|/p|/div)>','\n',value[field],flags=re.I)
                        return unescape(re.sub(r'<[^>]*>','',value)).strip()
                if key=='richTextMsg' and 'richTextList' in value:
                    segments=value['richTextList']
                    if not isinstance(segments,list) or not segments:
                        raise pages.Unverified('牛客富文本消息正文类型待核验')
                    parts=[]
                    for segment in segments:
                        if not isinstance(segment,dict):
                            raise pages.Unverified('牛客富文本消息正文类型待核验')
                        part=segment.get('text')
                        if part is not None and not isinstance(part,str):
                            raise pages.Unverified('牛客富文本消息正文类型待核验')
                        if isinstance(part,str):parts.append(part)
                    body=''.join(parts).strip()
                    if not body:raise pages.Unverified('牛客富文本消息正文类型待核验')
                    return body
        exam=content.get('examInviteMsg')
        if isinstance(exam,dict):return f"[笔试/测评邀请] {exam.get('title') or exam.get('text') or ''}".strip()
        if isinstance(content.get('resumeExchangeMsg'),dict):return '[请求交换简历]'
        if isinstance(content.get('resumeMsg'),dict):return '[简历消息]'
        for key,label in (('resumeRequestMsg','[简历请求]'),('interviewInviteMsg','[面试卡片]'),
                          ('interviewMsg','[面试卡片]'),('fileMsg','[文件]'),('videoMsg','[视频]'),
                          ('audioMsg','[语音]'),('jobCardMsg','[职位卡片]')):
            if isinstance(content.get(key),dict):return label
        link=content.get('linkMsg')
        if isinstance(link,dict):return link.get('title') or link.get('url') or '[链接消息]'
        if isinstance(content.get('imageMsg'),dict):return '[图片消息]'
        if isinstance(content.get('emojiMsg'),dict):return '[表情消息]'
        if isinstance(content.get('revokeMsg'),dict):return None
        if isinstance(content.get('systemMsg'),dict):return None
        # The envelope's type key is safe to expose; never serialize payloads.
        keys=[k for k,v in content.items() if v is not None]
        if (len(keys)==1 and keys[0] not in {'textMsg','richTextMsg','linkMsg','msgWithOption'}
                and re.fullmatch(r'[a-zA-Z][a-zA-Z0-9]{0,39}Msg',keys[0])):
            return '[未知消息类型:'+keys[0]+']'
    raise pages.Unverified('牛客消息方向、时间或正文类型待核验')


def events(data,row,since=None,*,require_latest=True):
    d=flow.read_api(data)
    s=summary(row)
    if (not s or str(data.get('conversation_id'))!=s.conversation_id
        or not flow.identifier(data.get('owner_id')) or not flow.identifier(row.get('hrId'))
        or not isinstance(d,dict) or not isinstance(d.get('messageList'),list)):
        raise pages.Unverified('牛客消息会话或方向无法关联')
    messages=d['messageList']
    if require_latest and not any(str(m.get('id'))==s.last_message_id for m in messages if isinstance(m,dict)):
        raise pages.Unverified('牛客最新消息尚未读到，保留游标')
    out=[];seen=set()
    for m in messages:
        if not isinstance(m,dict) or not flow.identifier(m.get('id')):raise pages.Unverified('牛客消息 ID 缺失')
        mid=str(m['id'])
        if mid in seen:raise pages.Unverified('牛客消息 ID 重复')
        seen.add(mid)
        if m.get('conversationId') is not None and str(m['conversationId'])!=s.conversation_id:
            raise pages.Unverified('牛客消息属于其他会话')
        sender=m.get('sender');stamp=m.get('createTime')
        if type(stamp) not in (int,float) or not math.isfinite(stamp) or stamp<=0:
            raise pages.Unverified('牛客消息方向、时间或正文类型待核验')
        if sender==0 or str(sender)=='0':continue
        if not flow.identifier(sender) or str(sender) not in {str(row['hrId']),str(data['owner_id'])}:
            raise pages.Unverified('牛客消息方向、时间或正文类型待核验')
        body=_extract_body(m.get('content'))
        if body is None:continue
        if not isinstance(body,str):
            raise pages.Unverified('牛客消息方向、时间或正文类型待核验')
        if since is not None and stamp/1000<=since:continue
        out.append(ReplyEvent('nowcoder',s.conversation_id+':'+mid,str(row['jobId']),
            '',row.get('jobName',''),'outgoing' if str(sender)==str(data['owner_id']) else 'incoming',
            body,stamp/1000,'https://www.nowcoder.com/users/notice/jobAssistant?id='+s.conversation_id,
            {'recruitment':True}))
    return out
