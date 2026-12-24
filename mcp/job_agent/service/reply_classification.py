"""Rules first, bounded optional model fallback using the shared request interface.

Never sends or accepts invitations. Model errors are terminal observable fallbacks,
not retries. Historical replay supplies explicit reply IDs to an isolated store.
"""
import json
import re
from pathlib import Path
from job_agent.service.model_requests import ModelRequest, request_completion, resolve_key, ProviderRejected, ProviderUnknown
from job_agent.store import signals as sql

CATEGORIES={'interview','resume_request','rejection','question','other'}
ACTIONABLE_CATEGORIES=('interview','resume_request','question')
REPLY_PRIORITY={'interview':0,'resume_request':1,'question':2,'other':3,'rejection':4}
REPLY_SHORT_LABELS={'interview':'面试','resume_request':'要简历','question':'提问','other':'回复','rejection':'拒绝'}
FORMS={'online','onsite','phone','unknown'}

from job_agent.config.llm import provider_settings
from job_agent.service.prompt_files import render_prompt


def evidence(body):
    form='online' if re.search(r'线上|视频|腾讯会议|飞书会议|远程面试',body) else 'onsite' if re.search(r'线下|现场|来公司|到公司',body) else 'phone' if re.search(r'电话|通话',body) else 'unknown'
    # Preserve source wording only; do not fabricate a timestamp from relative text.
    times=re.findall(r'(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]|\d{4}-\d{1,2}-\d{1,2}|(?:本周|下周|周|星期)[一二三四五六日天]|今天|明天|后天|今晚|上午|下午|晚上|中午|\d{1,2}[:：]\d{2}|[零一二两三四五六七八九十\d]{1,3}[点时](?:半|\d{1,2}分)?',body)
    return ' '.join(times),form


def result(category,confidence,body,*,source='rule',model='',error=''):
    time_text,form=evidence(body)
    return dict(category=category,confidence=confidence,source=source,model=model,error=error,
                time_text=time_text if category=='interview' else '',form=form if category=='interview' else 'unknown')


def rule(body):
    if re.fullmatch(r'\s*(?:您好|你好)(?:啊)?[，,！!。\s]*(?:(?:可以)?聊一聊[~～！!。\s]*)?',body):
        return result('other',.99,body)
    # A screening questionnaire can mention rejection criteria; it still asks for a reply.
    if re.search(r'(?:回答|回复|解答|填写).{0,12}(?:以下|下列|几个|问题)|(?:以下|下列|几个).{0,12}问题|回答完.{0,12}(?:附|发|简历)',body):
        return result('question',.96,body)
    if re.search(r'不(?:太|很|完全|够)?匹配|不太合适|不是很合适|不合适|不符合|暂不考虑|暂不安排面试|不[再]?安排面试|取消面试|婉拒|暂时不招|已招满|(?:职位|岗位)(?:已)?关闭|祝[您你].*(?:工作|前程)|经验不足|(?:简历|经历|经验).{0,30}(?:招聘要求|岗位要求).{0,8}(?:出入|差距)',body):
        return result('rejection',.95,body)
    if (re.search(r'面试|面谈',body) and re.search(r'邀请|邀约|方便|安排|参加|有空|过来|来公司|到公司|可以.*[吗么？?]',body)
            and not re.search(r'面试流程|负责面试|暂不|不安排|无需面试|合适.{0,8}(?:面试|约面)|(?:评估|筛选|审核|通过).{0,8}(?:后|再)',body)):
        return result('interview',.95,body)
    if re.search(r'(?:发|提供|发送|投递|上传|要).{0,12}简历|简历.{0,8}(?:发|提供|给)',body):
        return result('resume_request',.95,body)
    return None


def parse_result(response,body,settings):
    try:
        choice=response['choices'][0]
        if choice.get('finish_reason')!='stop' or choice['message'].get('refusal'): raise ValueError()
        value=json.loads(choice['message']['content'])
        if not isinstance(value,dict) or set(value)!={'category','confidence','time_text','form'}: raise ValueError()
        if value['category'] not in CATEGORIES or value['form'] not in FORMS: raise ValueError()
        if type(value['confidence']) not in (int,float) or not 0<=value['confidence']<=1: raise ValueError()
        if not isinstance(value['time_text'],str) or len(value['time_text'])>200 or (value['time_text'] and value['time_text'] not in body): raise ValueError()
        _,observed_form=evidence(body)
        if value['form']!='unknown' and value['form']!=observed_form: raise ValueError()
        if value['category']=='interview' and value['confidence']<.8: raise ValueError()
        out=result(value['category'],value['confidence'],body,source='model',model=settings.model)
        if value['category']=='interview': out.update(time_text=value['time_text'],form=value['form'])
        elif value['time_text'] or value['form']!='unknown': raise ValueError()
        return out
    except (KeyError,IndexError,TypeError,ValueError,AttributeError):
        raise ValueError('Invalid classification result') from None


def rule_question(body):
    """Detect direct Chinese/English recruiter questions without requiring trailing punctuation."""
    text = (body or '').strip()
    if not text:
        return False
    return bool(re.search(
        r'[?？]|请问|是否|几年|什么时候|能不能|能否|可否|[吗么呢嘛](?:[？?！!。，,、；;\s]|$)',
        text,
    ))


def effective_category(row):
    """Derive effective intent from rules first, rescuing missed questions stored as 'other'."""
    body = row.get('body') or ''
    found = rule(body)
    if found:
        return found['category']
    stored = row.get('classification')
    if stored in (None, '', 'other') and rule_question(body):
        return 'question'
    return stored


def classify(body,settings,*,use_model=False,config=None,run_id=None):
    found=rule(body)
    if found: return found
    if not use_model:
        return result('question' if rule_question(body) else 'other',.7,body)
    if not body.strip() or len(body)>settings.max_input_chars:
        return result('other',0,body,source='fallback',error='invalid_input')
    if config is None:
        from job_agent.config import load_config
        config=load_config()
    settings=provider_settings(config,'reply_classification')
    import uuid
    run_id=run_id or uuid.uuid4().hex
    payload={'model':settings.model,'service_tier':settings.service_tier,
             'max_completion_tokens':settings.max_completion_tokens,
             'response_format':{'type':'json_object'},
             'messages':[{'role':'system','content':render_prompt('reply_classification',config)},{'role':'user','content':json.dumps({'message':body},ensure_ascii=False)}]}
    request = ModelRequest(config, 'reply_classification', run_id,
        transport=request_completion, credential_resolver=resolve_key)
    call_id,reason=request.reserve()
    if not call_id:return result('other',0,body,source='fallback',error=reason)
    try:
        response,_=request.complete(payload)
    except Exception as exc:
        out=result('other',0,body,source='fallback',model=settings.model,error='provider_unavailable')
        out['failure_kind'] = str(exc) if isinstance(exc,ProviderRejected) and re.fullmatch(r'HTTP_\d{3}',str(exc)) else exc.failure_kind if isinstance(exc,ProviderUnknown) else 'unavailable'
        return out
    try: return parse_result(response,body,settings)
    except ValueError:
        return result('other',0,body,source='fallback',model=settings.model,error='invalid_model_result')


def classify_pending(store,config,*,reply_ids=None,model_limit=None,platform=None):
    options=config.engine.monitor
    if not options.classification_enabled: return {'classified':0,'model_calls':0}
    sql.recover_classifications(store)
    cap=options.classification_model_limit if model_limit is None else min(options.classification_model_limit,max(0,model_limit))
    import uuid
    run_id=uuid.uuid4().hex
    count=calls=0
    for reply in sql.pending_replies(store,len(reply_ids) if reply_ids is not None else options.classification_batch_limit,reply_ids=reply_ids,platform=platform):
        if not sql.claim_classification(store,reply['id']): continue
        # Status-only/excerpt/legacy synthetic events are not HR message evidence.
        if reply['id_origin']!='platform' or reply['is_excerpt']:
            out=result('other',0,reply['body'],source='excluded')
        else:
            use_model=options.classification_model_enabled and calls<cap
            needs_model=use_model and rule(reply['body']) is None
            if needs_model: calls+=1
            out=classify(reply['body'],config.scoring,use_model=use_model,config=config,run_id=run_id)
        count+=sql.save_classification(store,reply['id'],out)
    return {'classified':count,'model_calls':calls}
