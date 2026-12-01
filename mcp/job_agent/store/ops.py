"""Ops job IPC in the existing v7 journal; read-only deployment artifact adapter."""
import json
import re
from pathlib import Path


def task_id(task):
    task=Path(task)
    return 'ops-task:'+task.parent.name+':'+task.name


def save_task(store,task,command,repo,timeout):
    store.save_run('ops_task',dict(task=str(task),command=command,repo=str(repo),timeout=timeout),run_id=task_id(task))


def load_task(store,key):
    row=store.connection.execute('SELECT summary FROM runs WHERE kind=? AND run_id=?',('ops_task',key)).fetchone()
    if row is None: raise ValueError('Unknown ops task')
    return json.loads(row[0])


def save_result(store,key,result):
    store.append_event(result,source_key='ops-result:'+key)


def result(store,task):
    row=store.connection.execute('SELECT summary FROM events WHERE source_key=?',('ops-result:'+task_id(task),)).fetchone()
    return json.loads(row[0]) if row else {}


def read_json(path,default):
    try: return json.loads(Path(path).read_text())
    except (OSError,ValueError): return default


def deployment_health(home):
    state=read_json(Path(home)/'deployment-state.json',{})
    history=state.get('history',[])
    outcomes=sorted((Path(home)/'deployments').glob('*/outcome.json'))
    if not history and not outcomes: return 'unknown'
    name=outcomes[-1].parent.name if outcomes else history[-1]
    if not isinstance(name,str) or Path(name).name!=name: return 'unknown'
    outcome=read_json(Path(home)/'deployments'/name/'outcome.json',{})
    return 'healthy' if outcome.get('status')=='deployed' and outcome.get('health') else 'failed'


def decision(task):
    return read_json(Path(task)/'decision.json',{})


def successful_current_deployment(home):
    """Read deploy.py's authoritative successful receipt for the current snapshot."""
    current=(Path(home)/'runtime/current').resolve()
    runtimes=(Path(home)/'runtime').resolve()
    if current.parent != runtimes: return None
    manifest=read_json(current/'deployment.json', {})
    if not isinstance(manifest,dict): return None
    revision=manifest.get('commit')
    if manifest.get('ready') is not True or not re.fullmatch('[a-f0-9]{40}', revision or ''): return None
    state=read_json(Path(home)/'deployment-state.json', {})
    history=state.get('history', []) if isinstance(state,dict) else []
    if (not isinstance(history,list) or not history or not isinstance(history[-1],str)
            or history[-1] in ('.','..')
            or not re.fullmatch('[A-Za-z0-9_.-]+', history[-1])): return None
    outcome_path=Path(home)/'deployments'/history[-1]/'outcome.json'
    outcome=read_json(outcome_path, {})
    if not isinstance(outcome,dict): return None
    health=outcome.get('health')
    if (outcome.get('status') != 'deployed' or outcome.get('commit') != revision
            or Path(outcome.get('runtime', '')).resolve() != current
            or not isinstance(health, dict) or health.get('state') != 'running'
            or type(health.get('last_poll_at')) not in (int,float)
            or type(health.get('started_at')) not in (int,float)
            or health['started_at'] <= 0
            or health['last_poll_at'] < health['started_at']): return None
    if deployment_health(home) != 'healthy': return None
    return dict(sha=revision, deployed_at=health['last_poll_at'], health='healthy')
