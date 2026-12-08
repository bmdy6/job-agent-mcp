"""Read-only Web Chat projections; auth parameters never leave page JavaScript."""
import math
import hashlib
import json
import re
from job_agent.platforms.base import ConversationSummary, ReplyEvent
from . import pages

READY_JS = r'''async () => { /* maimai.chat_ready */
 const visible=e=>!!e.getClientRects().length;
 const state=()=>{
 const text=document.body?.innerText||'';
 const risk=[...document.querySelectorAll('[role=dialog],[role=alert],.geetest_panel,[class*=captcha],iframe[src*=captcha]')]
 .filter(visible).some(e=>/验证码|安全验证|操作频繁|账号异常|访问异常/.test(e.innerText)||e.matches('.geetest_panel,[class*=captcha],iframe[src*=captcha]'));
 const login=/\/(login|passport)(\/|\?|$)/.test(location.pathname)||
 [...document.querySelectorAll('[role=dialog],[class*=login],[class*=Login]')].filter(visible).some(e=>/登录|扫码/.test(e.innerText));
 const observed=performance.getEntriesByType('resource').some(e=>{
 const u=new URL(e.name);return u.origin===location.origin&&u.pathname==='/sdk/chat/msg/v5/get_msg_by_ldtime';});
 return {url:location.href,risk,login,observed,ready:document.readyState==='complete'&&text.length>=30};};
 for(let i=0;i<32;i++){const s=state();if(s.risk||s.login||s.observed)return s;
 await new Promise(resolve=>setTimeout(resolve,250));}return state();
}'''

# Reuse only the observed same-origin URL, never synthesize credentials in Python.
OBSERVED_JS = r'''
 const entry=performance.getEntriesByType('resource').filter(e=>{
 const u=new URL(e.name);return u.origin===location.origin&&u.pathname==='/sdk/chat/msg/v5/get_msg_by_ldtime';}).at(-1);
 if(!entry)return null;
 const observed=new URL(entry.name);
'''


def roster_js(page=0):
    return 'async () => { /* maimai.roster */\n'+OBSERVED_JS+f'''
 observed.searchParams.set('page','{page}');
 const r=await fetch(observed.href,{{method:'GET',credentials:'include'}});
 return {{...await r.json(),status:r.status}};
}}'''


def messages_js(mid, before_did=0):
    if not identifier(mid):raise ValueError('Invalid conversation ID')
    if not (type(before_did) is int and before_did==0 or identifier(before_did)):raise ValueError('Invalid message cursor')
    return 'async () => { /* maimai.messages */\n'+OBSERVED_JS+'''
 const url=new URL('/groundhog/msg/v5/get_dlg',location.origin);
 for(const key of ['u','channel','version','_csrf','_csrf_token','ver_code','push_permit','appid']){
 if(observed.searchParams.has(key))url.searchParams.set(key,observed.searchParams.get(key));}
 url.searchParams.set('mid','MID');url.searchParams.set('before_did','BEFORE');url.searchParams.set('count','10');
 const r=await fetch(url.href,{method:'GET',credentials:'include'});
 return {...await r.json(),status:r.status};
}'''.replace("'MID'",repr(str(mid))).replace('BEFORE',str(before_did))


def history(page, conversation_id, *, previous_id=None, since=None):
    """Do not acknowledge a conversation unless its bounded history is complete."""
    before=0
    for _ in range(5):
        data=read_api(page.evaluate(messages_js(conversation_id,before)))
        yield data
        items=data['dialogues']
        if (len(items)<10 or any(str(m.get('id'))==previous_id for m in items)
                or (previous_id is None and since is not None and any(m['crtimestamp']<=since for m in items))):return
        if any(not identifier(m.get('id')) for m in items):
            raise pages.Unverified('脉脉消息分页缺少稳定 ID；保留游标')
        oldest=min(int(m['id']) for m in items)
        if before and oldest>=before:raise pages.Unverified('脉脉消息分页未向后推进；保留游标')
        before=oldest
    raise pages.Unverified('脉脉消息分页超出安全上限；保留游标')


def identifier(value):
    return (type(value) is int and value>0) or (isinstance(value,str) and value.isascii() and value.isdigit() and int(value)>0)


def conversation_url(row):
    uid=(row.get('u2') or {}).get('id')
    return f'https://maimai.cn/chat?target={uid}' if identifier(uid) else 'https://maimai.cn/chat'


def timestamp(value):
    return type(value) in (int,float) and math.isfinite(value) and value>0


def read_api(data):
    if not isinstance(data,dict):raise pages.Unverified('脉脉消息响应不可读')
    if data.get('status') in (401,403):raise pages.LoginRequired('脉脉消息登录失效')
    if data.get('status')!=200 or data.get('result')!= 'ok':
        raise pages.Unverified('脉脉消息 API 未确认成功')
    return data


def roster(data):
    data=read_api(data)
    if (not isinstance(data.get('messages'),list) or type(data.get('count')) is not int
        or data['count']<0 or type(data.get('hasmore')) not in (int,bool) or data['hasmore'] not in (0,1)):
        raise pages.Unverified('脉脉会话列表结构不可读')
    return data


def summary(row):
    if not isinstance(row,dict):raise pages.Unverified('脉脉会话结构不可读')
    u2=row.get('u2')
    if row.get('id')==1 or row.get('deleted') or not u2:return None
    if not isinstance(u2,dict):raise pages.Unverified('脉脉联系人结构不可读')
    if (u2.get('company') in {'脉脉','企业号'} or u2.get('position') in {'官方账号','运营'}
        or u2.get('name') in {'脉脉官方服务','脉脉','活动运营官','人脉小助手','求职小助手'}):return None
    latest=row.get('latest_dialog');unread=row.get('badge',0)
    stamp=row.get('status_timestamp') or row.get('latest_dialog_timestamp')
    if (not identifier(row.get('id')) or not isinstance(latest,dict) or not identifier(latest.get('id'))
        or type(unread) is not int or unread<0 or not timestamp(stamp)):
        raise pages.Unverified('脉脉会话稳定 ID、时间或未读数缺失')
    return ConversationSummary(str(row['id']),str(latest['id']),unread,float(stamp))


def events(data,row,since=None,*,require_latest=True):
    data=read_api(data);s=summary(row);items=data.get('dialogues')
    if not s or not isinstance(items,list):raise pages.Unverified('脉脉对话结构不可读')
    ids=set()
    for d in items:
        if (not isinstance(d,dict) or (d.get('id') is not None and not identifier(d['id'])) or str(d.get('mid'))!=s.conversation_id
            or not timestamp(d.get('crtimestamp')) or type(d.get('is_me')) not in (int,bool)
            or d['is_me'] not in (0,1) or type(d.get('type')) is not int or not isinstance(d.get('text'),str)):
            raise pages.Unverified('脉脉消息身份、方向、时间或正文不可读')
        if d.get('id') is not None:ids.add(str(d['id']))
    if require_latest and s.last_message_id not in ids:raise pages.Unverified('脉脉最新消息尚未读到，保留游标')
    center=next((d['common_card']['center'] for d in items if isinstance(d.get('common_card'),dict)
                 and isinstance(d['common_card'].get('center'),dict)),{})
    link=center.get('link_object') or {}
    if not isinstance(link,dict):raise pages.Unverified('脉脉职位卡片结构不可读')
    title=center.get('title') or '';salary=center.get('sub_title') or ''
    company=link.get('title') or row['u2'].get('company','')
    if any(not isinstance(v,str) for v in (title,salary,company,row['u2'].get('name',''),row['u2'].get('position',''))):
        raise pages.Unverified('脉脉职位或联系人正文不可读')
    job_title=(f'{title}（{salary}）' if salary else title) if title else f"{row['u2'].get('name','')} · {row['u2'].get('position','')}".strip(' ·')
    has_text=any(d['type']!=124 and d['text'].strip() for d in items)
    out=[];seen=set()
    for d in sorted(items,key=lambda d:d['crtimestamp']):
        body=d['text'];stamp=float(d['crtimestamp'])
        if d['type']==124 and d.get('common_card'):
            if has_text:continue
            body=f"[职位邀请] {title} {salary} · {company}".strip()
        if not body.strip() or body.strip()=='超过30天未沟通，消息记录将清除':continue
        direction='outgoing' if d['is_me'] else 'incoming'
        mid=str(d['id']) if d.get('id') is not None else 'fingerprint:'+hashlib.sha256(
            json.dumps([s.conversation_id,stamp,direction,d['type'],body],ensure_ascii=False).encode()).hexdigest()
        if mid in seen:continue
        seen.add(mid)
        if since is not None and stamp<=since:continue
        recruitment=bool(center or re.search(r'hr|招聘|猎头|人力资源|recruit|talent',row['u2'].get('position',''),re.I))
        out.append(ReplyEvent('maimai',f"{s.conversation_id}:{mid}",f'maimai-chat:{s.conversation_id}',
                              company,job_title,direction,body,stamp,conversation_url(row),
                              {'recruitment':recruitment}))
    return out
