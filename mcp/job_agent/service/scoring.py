"""Owned paid scoring. Preview is read-only; only confirmed workers call providers."""
from job_agent.observability import observed, report_error
import hashlib
from http.client import HTTPConnection, HTTPSConnection
import json
from pathlib import Path
import uuid
from urllib.parse import urlsplit

from job_agent.config import load_config
from job_agent.store import Store
from job_agent.store import scoring as sql
import job_agent.user_data as user_data

from job_agent.config.llm import provider_settings, provider_settings_chain
from job_agent.service.model_requests import ModelRequest, ProviderRejected, resolve_key
from job_agent.service import model_requests
from job_agent.service.prompt_files import render_prompt



def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def resume_file(settings):
    from job_agent.config import job_agent_home
    raw=settings.resume_path or ''
    if not str(raw).strip():
        raise ValueError('Resume file missing: scoring.resume_path is empty')
    return Path(str(raw).replace('$JOB_AGENT_HOME',str(job_agent_home()))).expanduser()


def materials(settings):
    # Scoring uses an explicit UTF-8 main resume; no implicit newest-file selection.
    path=resume_file(settings)
    if not path.is_file():
        raise ValueError(f'Resume file missing: {path} does not exist')
    try:
        resume=path.read_text(encoding='utf-8')
    except UnicodeError:
        raise ValueError(f'Resume file is not valid UTF-8: {path}') from None
    except OSError as exc:
        raise ValueError(f'Resume file unreadable: {path} ({exc.strerror or "os error"})') from None
    if not resume.strip():
        raise ValueError(f'Resume file is empty: {path}')
    try:
        experiences=[user_data.experience_get(i['id']) for i in user_data.experience_list()]
    except (OSError,UnicodeError,ValueError):
        raise ValueError('Experience files under experience/ are unreadable') from None
    result={'resume':resume,'experiences':experiences}
    if len(json.dumps(result,ensure_ascii=False))>settings.max_input_chars:
        raise ValueError(f'Scoring materials exceed scoring.max_input_chars ({settings.max_input_chars})')
    return result


def build_request(job, material, settings):
    data={'candidate':material,'job':{k:job.get(k,'') for k in ('title','company','city','salary','jd')}}
    content=json.dumps(data,ensure_ascii=False)
    if len(content)>settings.max_input_chars:
        raise ValueError('Scoring input too large; no automatic truncation')
    return {'model':settings.model, **({'service_tier':settings.service_tier} if settings.service_tier else {}),
            'max_completion_tokens':settings.max_completion_tokens,'response_format':{'type':'json_object'},
            'messages':[{'role':'system','content':render_prompt('scoring')},{'role':'user','content':content}]}


def parse_result(payload):
    try:
        choice=payload['choices'][0]
        if choice.get('finish_reason')!='stop' or choice['message'].get('refusal'):
            raise ValueError('incomplete or refused')
        result=json.loads(choice['message']['content'])
        if (not isinstance(result,dict) or set(result)!={'score','reason'}
                or type(result['score']) is not int or not 0<=result['score']<=100
                or not isinstance(result['reason'],str) or not result['reason'].strip()
                or len(result['reason'])>6000):
            raise ValueError('invalid scoring result')
        return {'score':result['score'],'reason':result['reason'].strip()}
    except (AttributeError,KeyError,IndexError,TypeError,ValueError):
        raise ValueError('Invalid or incomplete model scoring result') from None


def request_completion(payload, settings, key):
    """Compatibility export, including the historical connection-factory seam."""
    factory = HTTPConnection if urlsplit(settings.base_url).scheme == 'http' else HTTPSConnection
    return model_requests.request_completion(payload, settings, key, connection_factory=factory)


def check_credentials(config):
    """Accept any resolvable provider, preserving the primary error on failure."""
    primary_error = None
    for _, settings in provider_settings_chain(config, 'scoring'):
        try:
            resolve_key(settings)
            return
        except (ValueError, OSError) as exc:
            if primary_error is None:
                primary_error = exc
    raise primary_error


def validate_ids(ids,settings):
    if (not isinstance(ids,list) or not 1<=len(ids)<=settings.max_jobs
            or any(not isinstance(i,str) or not i.isascii() or not i.isdigit() or int(i)<1 for i in ids)
            or len({int(i) for i in ids})!=len(ids)):
        raise ValueError('Select 1–'+str(settings.max_jobs)+' distinct owned job IDs')
    return [int(i) for i in ids]


def selection(store,ids):
    claimed=sql.claimed(store); jobs=[]; skipped=[]
    for ident in ids:
        row=store.get_job(ident)
        if row is None: raise ValueError('Own job not found: '+str(ident))
        reason=sql.skip_reason(row,claimed)
        if reason: skipped.append({'job_id':str(ident),'reason':reason})
        else: jobs.append(row)
    return jobs,skipped


def pending_count(store):
    claimed=sql.claimed(store)
    return sum(sql.skip_reason(j,claimed) is None for j in store.list_jobs())


def preview_scoring(job_ids):
    from job_agent.service.read_tools import snapshot
    settings=provider_settings(load_config(),'scoring')
    ids=validate_ids(job_ids,settings)
    with snapshot() as store:
        jobs,skipped=selection(store,ids)
        pending=pending_count(store)
    return {'backend':'own','estimated_requests':len(jobs),'pending_count':pending,
            'job_ids':[str(j['id']) for j in jobs],'skipped':skipped,
            'model':settings.model,'service_tier':settings.service_tier,
            'max_completion_tokens':settings.max_completion_tokens,
            'instruction':'每个岗位最多一次付费请求，无自动重试。先展示预计请求数，用户授权后 start_scoring(confirm=true)。'}


def start_scoring(job_ids,confirm=False):
    if confirm is not True: raise ValueError('启动评分需要用户授权，先预览请求数，授权后传入 confirm=true。')
    config=load_config()
    settings=provider_settings(config,'scoring'); ids=validate_ids(job_ids,settings)
    material=materials(settings); check_credentials(config)  # fail before reserving/spawning
    from job_agent.service import tasks
    tasks.status('scoring')  # Confirmed write path reconciles a dead worker, never replays requests.
    run_id=uuid.uuid4().hex
    with Store() as store:
        with store.transaction():
            jobs,skipped=selection(store,ids)
            if not jobs: raise ValueError('No eligible jobs; preview again')
            for job in jobs: build_request(job,material,settings)
            sql.reserve(store,run_id,jobs,material,settings,digest(settings.model_dump()))
        result=sql.public_run(store,run_id)
    try:
        task=tasks.start('scoring',run_id=run_id)
    except Exception:
        abandon_run(run_id,'worker_start_failed')
        raise RuntimeError('Scoring worker launch failed; inspect scoring_runs before any retry') from None
    return {'backend':'own','estimated_requests':len(jobs),'skipped':skipped,'run':result,'task':task}


def remaining_tokens(headers):
    try: return max(0,int(headers['x-ratelimit-remaining-tokens']))
    except (KeyError,TypeError,ValueError): return None


def request_budget(payload):
    # UTF-8 byte count upper bound, deliberately conservative; not a tokenizer estimate.
    return len(json.dumps(payload['messages'],ensure_ascii=False).encode())+payload['max_completion_tokens']+1024


@observed('scoring', id_argument='run_id')
def execute_run(run_id,should_stop=lambda:False):
    config=load_config()
    settings=provider_settings(config,'scoring')
    with Store() as store:
        run=sql.run(store,run_id)
        if not sql.begin_run(store,run_id): return sql.public_run(store,run_id)
        try:
            if run['config_hash']!=digest(settings.model_dump()):
                raise ValueError('scoring_config_changed')
            check_credentials(config); material=json.loads(run['materials_json'])
            remaining=None; attempted=False; rate_settings=settings
            for item in sql.items(store,run_id):
                if item['status']!='pending': continue
                job=json.loads(item['job_json']); ident=item['job_id']
                payload=build_request(job,material,settings)
                error=None
                if should_stop(): error='stopped'
                elif attempted and ((remaining is None and rate_settings.require_ratelimit_header)
                        or (remaining is not None and remaining<request_budget(payload))): error='rate_limit_budget'
                current=store.get_job(ident)
                if (not current or current['deleted_at'] or sql.imported_score(current)
                        or any(current[k]!=job[k] for k in ('title','company','city','salary','jd'))): error='job_changed'
                if error:
                    sql.update_item(store,run_id,ident,'blocked',error=error); continue
                # Atomic claim transition prevents a duplicate worker from paying twice.
                if not sql.begin_item(store,run_id,ident): continue
                request = ModelRequest(config, 'scoring', run_id, transport=request_completion,
                                       credential_resolver=resolve_key, unknown_status='provider_unknown')
                call_id,budget_reason=request.reserve()
                if not call_id:
                    sql.update_item(store,run_id,ident,'blocked',error=budget_reason); continue
                attempted=True
                try:
                    response,headers=request.complete(payload)
                except ProviderRejected as exc:
                    value=request.usage
                    report_error(exc,platform=job['platform'],stage='scoring')
                    sql.update_item(store,run_id,ident,'failed',error=str(exc),usage=value)
                    remaining=0; continue  # includes 429; no retry
                except Exception as exc:
                    value=request.usage
                    report_error(exc,platform=job['platform'],stage='scoring')
                    sql.update_item(store,run_id,ident,'unverified',error='provider_outcome_unknown',usage=value)
                    remaining=0; continue
                usage=request.usage
                usage['run_id']=run_id
                usage['call_id']=call_id
                remaining=remaining_tokens(headers)
                rate_settings=request.settings
                try:
                    result=parse_result(response)
                except ValueError as exc:
                    report_error(exc,platform=job['platform'],stage='scoring_parse')
                    sql.update_item(store,run_id,ident,'failed',error='invalid_model_result',remaining=remaining,usage=usage); continue
                served_settings=request.settings
                tier=response.get('service_tier') or served_settings.service_tier
                if not isinstance(tier,str) or tier not in {'priority','auto','default','flex','scale','fast'}: tier='unknown'
                served_payload = dict(payload, model=request.model.model)
                if request.model.service_tier is None:
                    served_payload.pop('service_tier', None)
                else:
                    served_payload['service_tier'] = request.model.service_tier
                sql.save_score(store,run_id,ident,result,served_settings,digest(served_payload),remaining,usage,tier,job)
        finally:
            # A worker crash after dispatch is uncertain and never automatically resubmitted.
            sql.settle(store,run_id)
        return sql.public_run(store,run_id)


def scoring_runs():
    from job_agent.service.read_tools import snapshot
    with snapshot() as store:
        ids=sql.recent_ids(store)
        return {'backend':'own','runs':[sql.public_run(store,i) for i in ids],'pending_count':pending_count(store)}


def score_trace(job_id):
    from job_agent.service.read_tools import snapshot
    with snapshot() as store:
        return sql.trace(store,job_id)


def setup_checks():
    config=load_config()
    settings=provider_settings(config,'scoring'); checks={}
    for name,check in [('scoring_credentials',lambda:check_credentials(config)),('resume',lambda:materials(settings))]:
        try:
            check(); checks[name]={'ok':True}
        except ValueError as exc:
            checks[name]={'ok':False,'reason':str(exc)}
    return checks


def abandon_run(run_id,error='worker_interrupted'):
    with Store() as store:
        sql.settle(store,run_id,error)
