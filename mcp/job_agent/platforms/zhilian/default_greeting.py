"""Observed 2026-11-27 desktop settings. No message composer or HR send is used."""
from job_agent.platforms.greeting import normalize_whitespace, WHITESPACE_PATTERN
from job_agent.platforms.zhilian.greeting import comparison, validation_reason

URL = 'https://i.zhaopin.com/im/greeting/setting'
NAV = '.greeting-left-nav__item >> nth=1'
ADD = '.greeting-panel__add-btn'
INPUT = '.phrase-modal textarea'
SAVE = '.phrase-modal__btn--ok'
READ = r'''() => { /* zhilian.default_greeting */
 const v=document.querySelector('.greeting-panel')?.__vue__;
 const rows=Object.values(v?.contentList||{}).flat();
 return {ready:v?.initialized===true && Array.isArray(rows) && rows.length>0,
 rows:rows.map(r=>({id:r.id,text:r.content,selected:r.defaultStatus===true})),
 origin:location.origin,path:location.pathname,
 login:/login|passport/.test(location.href),
 risk:[...document.querySelectorAll('[role=dialog],[role=alert],.verify-wrap')].filter(e=>e.getClientRects().length).some(e=>/验证码|安全验证|操作频繁/.test(e.innerText))};
}'''
EDITOR = "() => document.querySelector('.phrase-modal textarea')?.value"

def read(page):
    from job_agent.platforms.zhilian.pages import PlatformStateError
    data=page.evaluate(READ)
    if (not isinstance(data,dict) or not data.get('ready') or data.get('login') or data.get('risk')
            or data.get('origin')!='https://i.zhaopin.com' or data.get('path')!='/im/greeting/setting'):
        raise PlatformStateError('默认招呼语设置未就绪或登录/风控异常')
    rows=data.get('rows',[])
    if any(not isinstance(r.get('text'),str) or type(r.get('id')) is not int for r in rows):
        raise PlatformStateError('默认招呼语列表结构改变')
    selected=[r for r in rows if r.get('selected')]
    if len(selected)!=1:
        raise PlatformStateError('默认招呼语不唯一')
    return selected[0]['text'],rows

def wait_update(page, text, *, selected=False):
    """Observe the site's asynchronous acknowledgment; never replay a write."""
    import json
    script = r'''async () => { /* zhilian.wait_update */
      const read=READ, text=TEXT, selectedOnly=SELECTED;
      const until=Date.now()+12000;
      do {
        const d=read();
        if(d.login||d.risk||d.origin!=='https://i.zhaopin.com'||d.path!=='/im/greeting/setting')
          return {state:'blocked'};
        const normalize=s=>s.replace(new RegExp(WHITESPACE,'gu'),'');
        const rows=d.rows.filter(r=>normalize(r.text)===normalize(text));
        const panel=document.querySelector('.greeting-panel')?.__vue__;
        if(rows.length===1 && (selectedOnly
            ? rows[0].selected && d.rows.filter(r=>r.selected).length===1
            : panel?.modalVisible===false))return {state:'accepted'};
        const message=[...document.querySelectorAll('.ivu-message')].filter(e=>e.getClientRects().length).map(e=>e.innerText).join('\n');
        if(/敏感词/.test(message))return {state:'rejected',reason:'sensitive_content'};
        if(/保存失败|服务器异常|设置失败/.test(message))return {state:'rejected',reason:'site_rejected'};
        await new Promise(r=>setTimeout(r,100));
      }while(Date.now()<until);
      return {state:'timeout'};
    }'''
    # Replace code placeholders before inserting untrusted greeting literals.
    script=script.replace('new RegExp(WHITESPACE,', 'new RegExp('+json.dumps(WHITESPACE_PATTERN)+',',1)
    data=page.evaluate(script.replace('const read=READ, text=TEXT, selectedOnly=SELECTED;',
        'const read=('+READ+'), text='+json.dumps(text)+', selectedOnly='+str(selected).lower()+';',1))
    if not isinstance(data,dict) or data.get('state')!='accepted':
        if isinstance(data,dict) and data.get('reason') in {'risk_control','login_required'}:
            from job_agent.platforms.zhilian.pages import RiskControl, LoginRequired
            raise (RiskControl if data['reason']=='risk_control' else LoginRequired)('智联设置验证或登录状态异常；停止，不重试')
        if isinstance(data,dict) and data.get('reason')=='sensitive_content':
            raise ValueError('智联拒绝保存：内容包含敏感词；未修改默认项，不自动重试')
        raise ValueError('智联设置写入结果未确认；不刷新、不自动重试')


def synchronize(page, text, confirm=False):
    if type(confirm) is not bool: raise ValueError('confirm must be boolean')
    current,rows=read(page)
    equal=normalize_whitespace(current)==normalize_whitespace(text)
    result={'current':current,'desired':text,'different':not equal,'changed':False,'verified':equal,
            'comparison':comparison(current,text)}
    matches=[r for r in rows if normalize_whitespace(r['text'])==normalize_whitespace(text)]
    reason=validation_reason(text)
    if not reason and len(matches)>1: reason='ambiguous_match'
    plan=('blocked' if reason else 'unchanged' if equal else 'reuse' if matches else 'create')
    result.update(plan=plan,executable=not bool(reason),reason=reason)
    if not confirm: return result
    if reason:
        raise ValueError({'empty_greeting':'招呼语不能为空',
            'ambiguous_match':'目标招呼语未唯一命中；不重复保存',
            'editor_length_exceeded':'智联设置编辑器上限200 UTF-16单位；拒绝截断'}[reason])
    if equal: return result
    if not matches:
        page.click(ADD)
        page.fill(INPUT,text,newline='insert_text')
        if normalize_whitespace(page.evaluate(EDITOR) or '')!=normalize_whitespace(text): raise ValueError('编辑器回读不一致，未保存')
        page.click(SAVE)  # never replay an uncertain save
        wait_update(page,text)
        page.goto(URL,wait_ms=15000)
        page.wait_for('.greeting-left-nav__item')
        page.click(NAV)
        page.wait_for('.greeting-list__item')
        _,rows=read(page)
        matches=[r for r in rows if normalize_whitespace(r['text'])==normalize_whitespace(text)]
    if len(matches)!=1: raise ValueError('目标招呼语未唯一命中；不重复保存')
    page.click('#greeting-item-'+str(matches[0]['id'])+' .greeting-list__default')
    wait_update(page,text,selected=True)
    page.goto(URL,wait_ms=15000)
    page.wait_for('.greeting-left-nav__item')
    page.click(NAV)
    page.wait_for('.greeting-list__item')
    actual,_=read(page)
    if normalize_whitespace(actual)!=normalize_whitespace(text): raise ValueError('站内默认招呼语写后回读失败；不自动重试')
    return {**result,'changed':True,'verified':True,'comparison':comparison(actual,text)}
