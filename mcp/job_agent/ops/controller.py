"""Durable, serialized local automation. External ambiguities are held, never retried blindly."""
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from zoneinfo import ZoneInfo
from job_agent.ops.invocation import fixer_command
from job_agent.ops.check import collect, render, read_json, epoch, problem
from job_agent.ops.github import GitHub, merge_gate, same_repository, stale_base, GitHubCommandError, GitHubRemoteError
from job_agent.store import ops as journal
from job_agent.ops import incidents
from job_agent.platforms.spec import PLATFORM_LABELS
from job_agent.user_action import account_action, account_reason, retire_account_entry

_CHILDREN=[]


@contextmanager
def lock(home):
    folder=Path(home)/'ops'; folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd=os.open(folder/'controller.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else: yield True
    finally: os.close(fd)


def state(store):
    return store.latest_run('ops_state') or {'items':{},'slots':{}}


def save(store, value):
    store.save_run('ops_state',value,run_id='ops:state')


def enqueue(store, config, key, title, body, *, topic='ops'):
    if not config.notify.enabled: return
    from job_agent.textfmt import split_parts
    for name,ch in config.notify.channels.items():
        if not (ch.enabled and ch.type=='telegram'): continue
        for i,part in enumerate(split_parts(body)):
            effective_topic = 'user_action' if key.startswith(('user_action:', 'manual-pr:')) else topic
            store.enqueue_notification(f'ops:{key}:{name}:{i}',name,title,part,kind='ops',topic=effective_topic)


def drain(store, config, *, sender=None):
    from job_agent.notify import send_one
    from job_agent.store.notifications import notification_sender
    sender=sender or send_one
    with notification_sender(time.monotonic()+10,store):
        for entry in store.notifications(pending=True):
            if entry['kind']!='ops': continue
            channel=config.notify.channels.get(entry['channel'])
            if not config.notify.enabled or not channel or not channel.enabled: continue
            from job_agent.notification_topics import suppress
            if suppress(store, entry, config.notify, channel): continue
            key = re.match(r'ops:user:(platform-action:[^:]+:[^:]+:(?:base|unknown):[0-9]+:[0-9-]+):', entry.get('dedupe_key') or '')
            try:
                if key:
                    result=sender(channel,entry['title'],entry['body'],dedupe_key=key[1],outbox_store=store,
                                  topic='user_action',notify_settings=config.notify,keep_failed=True)
                else:
                    result=sender(channel,entry['title'],entry['body'],durable=False)
            except Exception: result={'success':False,'error_code':'transport'}
            if result.get('suppressed'):
                retire_account_entry(store, entry['id'])
                continue
            store.notification_result(entry['id'],result.get('success',False),
                result.get('error_code',''),next_retry_at=time.time()+300)


def run_check(store, config, home, at, *, push=True):
    report=collect(store,config,home,at)
    local=datetime.fromtimestamp(at,ZoneInfo(config.engine.timezone))
    if local.strftime('%H:%M')>=config.ops.rules.zero_success_after:
        from job_agent.ops.replies import funnel
        report['funnel']=funnel(store,config,at)
    report['run_id']='ops_check:'+uuid.uuid4().hex
    control=Controller(store,config,home)
    control.discover(report,at)
    pending=incidents.rows(control.data,opened=True)
    report['incident_counts']={owner:sum(r['owner']==owner for r in pending) for owner in incidents.OWNERS}
    with (nullcontext() if store.connection.in_transaction else store.transaction()):
        store.save_run('ops_check',report)
        if push:
            enqueue(store,config,report['run_id'],'job-agent 运维自检',render(report))
            if 'funnel' in report:
                # Keep operational errors out of the delivery-only Telegram view.
                body = render(report).split('求职漏斗', 1)[1]
                enqueue(store,config,report['run_id']+':funnel','📮 每日投递漏斗',body,topic='delivery_summary')
    return report


def reminder(store, config, at):
    from job_agent.ops.replies import pending, render
    rows=pending(store,config)
    if rows:
        enqueue(store,config,'reply:'+str(at),'待你回复',render(rows),topic='reply_reminder')
    return len(rows)


def launch_fixer(task, command, repo, timeout):
    from job_agent.config import job_agent_home
    from job_agent.store import Store
    with Store(job_agent_home()/'jobs.sqlite3') as db:
        journal.save_task(db,task,command,repo,timeout)
    with (task/'supervisor.log').open('ab') as log:
        child=subprocess.Popen([sys.executable,'-m','job_agent.ops.worker',journal.task_id(task)],
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
    _CHILDREN.append(child)
    return child.pid


def deploy_main(config, merge_sha, *, runner=subprocess.run):
    """Only a clean configured main checkout, pinned to the confirmed merge, may deploy.

    deploy.py's transaction restores runtime/database/plists on failure. Do not
    call --rollback again: that would undo the preceding successful release.
    """
    repo=Path(config.ops.repo_path).expanduser().resolve()
    env=dict(os.environ,PATH=str(Path.home()/'.local/bin')+':/opt/homebrew/bin:'+os.environ.get('PATH',''))
    def run(args, timeout=60):
        return runner(args,cwd=repo,env=env,text=True,capture_output=True,check=True,timeout=timeout)
    if run(['git','branch','--show-current']).stdout.strip()!='main':
        raise ValueError('Deployment requires main checkout')
    if run(['git','status','--porcelain']).stdout.strip(): raise ValueError('Deployment checkout is dirty')
    origin=run(['git','remote','get-url','origin']).stdout.strip()
    origin_repository=origin.removesuffix('.git').split('github.com')[-1].lstrip('/:')
    if not same_repository(origin_repository,config.ops.repository):
        raise ValueError('Repository identity mismatch')
    run(['git','fetch','origin','main'])
    if run(['git','rev-parse','origin/main']).stdout.strip()!=merge_sha:
        raise ValueError('main advanced; human deployment review required')
    run(['git','merge','--ff-only','origin/main'])
    try:
        result=run([sys.executable,'scripts/deploy.py','--revision',merge_sha,'--health-timeout','900'],timeout=1800)
    except subprocess.CalledProcessError as error:
        if error.returncode == os.EX_TEMPFAIL and json.loads(error.stdout or 'null') == {'status':'deferred','reason':'daily_busy'}:
            return {'status':'deferred','reason':'daily_busy'}
        raise
    data=json.loads(result.stdout)
    if data.get('status')!='deployed' or data.get('commit')!=merge_sha or not data.get('health'):
        raise ValueError('Deployment health not confirmed')
    return data


class Controller:
    def __init__(self,store,config,home,*,github=None,fixer=launch_fixer,deployer=deploy_main,local_checks=None):
        self.store=store; self.config=config; self.home=Path(home)
        self.github=github or GitHub(config.ops.repository)
        self.fixer=fixer; self.deployer=deployer
        self.at=time.time()
        self._log_dirty=True
        self.data=state(store)
        self.verified_issues={}
        self.pass_errors=[]
        for item in self.data.get('items',{}).values():
            if 'owner' not in item:
                item['owner']='codex-deep' if item.get('failed_repairs',0)>=2 or item.get('phase') in ('held','held_running','halted') else 'auto-ops'
                if item['phase']=='halted': item['phase']='queued'
        from job_agent.ops.local import LocalChecks
        self.local_checks=local_checks or LocalChecks(self.github, config.ops)

    def persist(self):
        with (nullcontext() if self.store.connection.in_transaction else self.store.transaction()):
            self._log_dirty=incidents.sync(self.store,self.data,self.at) or self._log_dirty
            save(self.store,self.data)
        if not self.store.connection.in_transaction and self._log_dirty:
            incidents.export(self.store,self.home,self.at)
            self._log_dirty=False

    def ops_failure(self, stage, reason, at, *, event_key, pr=None):
        self.at=at
        f=dict(problem('all',reason,'mcp/job_agent/ops/controller.py'),stage=stage)
        item,amount=incidents.intake(self.data,f,self.config.ops.rules,at,event_key)
        if pr: item.update(pr=pr,pr_repository=self.config.ops.repository)
        self.persist()
        return item

    def escalate(self,item,at,reason):
        self.at=at
        item.update(owner='codex-deep',last_failure=reason,updated_at=at)
        if item['phase']=='held_running' and item.get('worker_owner','auto-ops')!='codex-deep' and item.get('task'):
            item.setdefault('uncertain_workers',[]).append(dict(task=item['task'],pid=item.get('pid'),started_at=item.get('started_at')))
            item['phase']='queued'
        if item['phase'] not in ('held_running','starting','fixing','awaiting_pr'):
            item['phase']='queued'
        self.persist()


    def notify(self,key,text, *, topic='ops', title='需要你处理｜job-agent 运维'):
        # Operational progress is local only. Only actual user-owned incidents notify.
        if key.startswith('user:'):
            enqueue(self.store,self.config,key,title,text,topic='user_action')
            return
        mapping={
            'local-general':'review_failed','local-security':'review_failed','local-cross':'review_failed',
            'review-policy':'review_failed','local-ci-infra':'ci_failed','local-exhausted':'fixer_failed',
            'local-no-head':'worker_unknown','local-worker':'worker_unknown','local-launch':'worker_unknown',
            'local-interrupted':'worker_unknown','worker-unknown':'worker_unknown','launch-unknown':'worker_unknown',
            'mutation-unknown':'worker_unknown','merge-failed':'merge_failed','deploy-failed':'deploy_failed',
            'issue-unknown':'worker_unknown','duplicate':'duplicate_issue','manual-pr':'protected_path',
            'breaker-write':'breaker_write_failed'}
        prefix=key.removeprefix('user_action:').split(':')[0]
        reason='review_failed' if prefix.startswith('local-review-') else mapping.get(prefix)
        if reason:
            pr_match=re.search(r'PR #(\d+)',text)
            self.ops_failure(prefix if reason!='review_failed' else 'review',reason,self.at,
                             event_key=key,pr=int(pr_match[1]) if pr_match else None)

    def fail(self, item, at, reason):
        self.at=at
        deep=item.get('owner')=='codex-deep'
        field='deep_failures' if deep else 'failed_repairs'
        item[field]=item.get(field,0)+1
        item.update(last_failure=reason,phase='queued',updated_at=at)
        item.pop('task',None)
        if deep and item[field]>=2:
            item.update(owner='user',phase='halted')
            platform=item['finding']['platform']
            if platform in self.config.engine.platforms:
                self.store.pause_platform(platform,'ops_deep_exhausted')
            else:
                # Self-ops faults disable only the failing automation feature.
                from job_agent.service.settings import update_settings
                try:
                    update_settings({'ops.auto_fix':False,'ops.auto_merge':False},confirm=True,
                                    actor='codex-deep',reason='deep_exhausted',source='ops')
                except Exception:
                    item['suspend_pending']=True
                self.config.ops.auto_fix=False; self.config.ops.auto_merge=False
            label = PLATFORM_LABELS.get(platform, 'job-agent 自动运维')
            impact = '该平台的自动操作已暂停。' if platform in self.config.engine.platforms else '正在停用自动修复和自动合并。'
            self.notify('user:'+item['finding']['fingerprint'],
                f'影响：{impact}自动修复已两次失败。\n你要做：查看运维记录与修复历史，确认故障解决后再恢复功能。'
                f'\n运维记录：{self.issue_link(item)}', title=f'需要你处理｜{label}：自动修复已停止')
        elif not deep and (item[field]>=self.config.ops.fixer.max_failed_repairs or reason in ('fixer_failed','no_unique_pr')):
            self.escalate(item,at,reason)
        if reason in ('fixer_failed','no_unique_pr'):
            self.ops_failure('fixer',reason,at,event_key=item['finding']['fingerprint']+':'+reason+':'+str(item.get('attempts',0)),pr=item.get('pr'))
        self.persist()

    def issue_link(self,item):
        number=item.get('issue')
        repository=item.get('issue_repository')
        if not number: return '尚未建立 Issue'
        if not repository: return f'Issue #{number} 的仓库归属待核对'
        return f'https://github.com/{repository}/issues/{number}'

    def issue_verified(self, fp, item):
        return self.verified_issues.get(fp)==(self.config.ops.repository.casefold(),item.get('issue'))

    def discover(self,report,at):
        self.at=at
        if report.get('run_id') and self.data.get('last_report')==report['run_id']: return
        self.data['last_report']=report.get('run_id')
        for f in report.get('incidents',report['problems']):
            if not f.get('reason_code') or f.get('placeholder'): continue
            safe=incidents.safe_finding(f)
            if not f.get('run_id'): f=dict(f,run_id=report.get('run_id',''))
            prior=self.data['items'].get(safe['fingerprint'])
            was_resolved=prior and prior['phase']=='resolved'
            source=f.get('source_window',report.get('run_id','unknown'))
            item,amount=incidents.intake(self.data,f,self.config.ops.rules,at,source,
                                       cumulative='source_window' in f)
            if was_resolved and amount and f.get('last_seen',at)>item.get('verified_at',0):
                self.fail(item,at,'recurrence')
                item['reopen_issue']=True
                item['issue_closed']=False
            pending_notice = item.get('pending_account_notice_at')
            if item['owner'] != 'user' or (not amount and pending_notice is None):
                continue
            if not self.config.notify.enabled:
                continue
            observed = f.get('last_seen', at) if amount else pending_notice
            try:
                action = account_action(self.config, self.store, safe['platform'], safe['reason_code'],
                                        impact='该平台的自动操作已遇到账号问题，可能暂停或跳过。',
                                        at=observed)
            except (OSError, sqlite3.Error):
                item['pending_account_notice_at'] = observed
                logging.getLogger(__name__).warning('account alert registration unavailable platform=%s', safe['platform'])
                continue
            item.pop('pending_account_notice_at', None)
            if action:
                key, title, body = action
            elif account_reason(safe['platform'], safe['reason_code']):
                continue  # The self-check may replay an incident verified as recovered.
            else:
                label = PLATFORM_LABELS.get(safe['platform'], 'job-agent 运维')
                key, title = safe['fingerprint'], f'需要你处理｜{label}：运维异常'
                body = (f"影响：该平台或功能的最近一次运行出现异常。\n原因码：{safe['reason_code']}"
                        f"\n你要做：打开工作台的运维记录，按原因码确认受影响的任务。\n运维记录：{self.issue_link(item)}")
            self.notify('user:'+key, body, title=title)
        self.persist()

    def begin_pass(self):
        self.pass_errors=[]
        self.data.pop('remote_errors', None)
        for item in self.data['items'].values():
            item.pop('remote_error', None)

    def pass_result(self):
        held=sum(i.get('phase') in ('held','merging','deploying','issue_pending')
                 for i in self.data['items'].values())
        return dict(status='partial' if self.pass_errors else ('held' if held else 'completed'),
                    held=held, failed=len(self.pass_errors), errors=self.pass_errors[:20])

    @contextmanager
    def remote_step(self, stage, item=None):
        """Isolate only adapter-classified remote faults; local bugs still propagate."""
        try:
            yield
        except (GitHubCommandError, GitHubRemoteError) as error:
            detail={'stage': stage, 'type': type(error).__name__}
            if isinstance(error, GitHubCommandError):
                detail.update(method=error.method, resource=error.resource, http_status=error.http_status)
            logging.getLogger(__name__).warning('ops remote unavailable stage=%s error_type=%s method=%s resource=%s http_status=%s',
                stage,detail['type'],detail.get('method','unknown'),detail.get('resource','unknown'),detail.get('http_status','unknown'))
            self.pass_errors.append(detail)
            target = item if item is not None else self.data.setdefault('remote_errors', {})
            target['remote_error'] = detail
            if item is not None:
                self.verified_issues.pop(item.get('finding', {}).get('fingerprint'), None)
            self.persist()

    def assign_issues(self,*,create=True,reconcile_only=False):
        repository=self.config.ops.repository
        self.verified_issues.clear()
        items=[(fp,item) for fp,item in self.data['items'].items() if item.get('phase')!='ignored']
        by_fp={}
        if create or reconcile_only or any(item.get('issue') for _,item in items):
            actor_id=self.github.api('/user').get('id')
            if type(actor_id) is not int or actor_id<1:
                raise GitHubRemoteError('actor_identity_unavailable')
            for issue in self.github.issues():
                fp=self.issue_fingerprint(issue,repository,actor_id)
                if fp: by_fp.setdefault(fp,[]).append(issue)
        for fp,item in items:
            with self.remote_step('assign_issue', item):
                existing=by_fp.get(fp,[])
                number=item.get('issue')
                bound_repository=item.get('issue_repository')
                if bound_repository and not same_repository(bound_repository,repository):
                    item['issue_binding_error']='repository_mismatch'
                    continue
                if number:
                    if len(existing)!=1 or existing[0]['number']!=number:
                        item['issue_binding_error']='issue_identity_unverified'
                        continue
                    if ((reconcile_only or item['phase'] in ('held','merging','deploying'))
                            and 'auto-ops' not in {v['name'] for v in existing[0].get('labels', [])}):
                        item['issue_binding_error']='issue_labels_unverified'
                        continue
                    self.bind_issue(fp,item,number)
                    if reconcile_only: continue
                    if item['phase']=='resolved' and not item.get('issue_closed'):
                        self.github.close_issue(number)
                        item['issue_closed']=True
                    if item.get('reopen_issue'):
                        self.github.reopen_issue(number)
                        item.pop('reopen_issue')
                    self.github.incident_labels(number,item.get('owner','auto-ops'),known_labels=existing[0].get('labels'))
                    continue
                if item['phase'] == 'held' and not existing: continue
                if item['phase'] == 'held' and (not same_repository(bound_repository, repository)
                        or any('auto-ops' not in {v['name'] for v in issue.get('labels', [])} for issue in existing)): continue
                if item['phase'] not in ('queued','issue_pending','halted','held'): continue
                if not create and not existing: continue
                if len(existing)>1:
                    item['phase']='held'
                    if not reconcile_only: self.notify('duplicate:'+fp,'发现重复运维 Issue，需要人工合并。')
                    continue
                if existing:
                    issue=existing[0]
                    self.bind_issue(fp,item,issue['number'])
                    if item['phase']!='halted': item['phase']='queued'
                    if reconcile_only:
                        continue
                    if issue.get('state')=='closed': item['reopen_issue']=True
                    self.persist()
                    if item.get('reopen_issue'):
                        self.github.reopen_issue(item['issue'])
                        item.pop('reopen_issue')
                    self.github.incident_labels(item['issue'],item.get('owner','auto-ops'),known_labels=issue.get('labels'))
                elif reconcile_only: continue
                elif item['phase']=='issue_pending':
                    item['phase']='held'
                    self.notify('issue-unknown:'+fp,'创建 Issue 的结果不明，需要人工核对；不会重复开单。')
                else:
                    item.update(phase='issue_pending',issue_repository=repository)
                    self.persist()
                    issue=self.github.create_issue({**item['finding'],'owner':item.get('owner','auto-ops')},item.get('run_id',''))
                    if self.issue_fingerprint(issue,repository,actor_id)!=fp:
                        item['issue_binding_error']='create_identity_unverified'
                        continue
                    self.bind_issue(fp,item,issue['number'])
                    item['phase']='queued'
        self.persist()

    @staticmethod
    def issue_fingerprint(issue,repository,actor_id):
        repository_url=issue.get('repository_url') or ''
        if repository_url.casefold()!=f'https://api.github.com/repos/{repository}'.casefold(): return None
        if (issue.get('user') or {}).get('id')!=actor_id: return None
        number=issue.get('number')
        if 'pull_request' in issue or type(number) is not int or number<1: return None
        matches=re.findall(r'<!-- job-agent-ops:([a-f0-9]{24}) -->',issue.get('body') or '')
        return matches[0] if len(matches)==1 else None

    def bind_issue(self,fp,item,number):
        repository=self.config.ops.repository
        item.update(issue=number,issue_repository=repository)
        item.pop('issue_binding_error',None)
        self.verified_issues[fp]=(repository.casefold(),number)

    def reconcile_fixers(self,at):
        self.at=at
        _CHILDREN[:]=[c for c in _CHILDREN if c.poll() is None]
        for item in list(self.data['items'].values()):
            item['uncertain_workers']=[worker for worker in item.get('uncertain_workers',[])
                                       if not journal.result(self.store,Path(worker['task'])).get('finished_at')]
            if item['phase'] not in ('fixing','starting','held_running'): continue
            task=Path(item['task'])
            result=journal.result(self.store,task)
            if result.get('finished_at'):
                if result.get('exit_code')==0:
                    if item.get('worker_owner')=='codex-deep' and self.deep_decision(item,task,at): continue
                    item['phase']='awaiting_pr'; item['updated_at']=at
                else:
                    if item.get('worker_owner')=='auto-ops': item['owner']='auto-ops'
                    self.fail(item,at,'fixer_failed')
            elif item['phase']!='held_running' and at-item['started_at']>(self.config.ops.deep_fixer if item.get('worker_owner')=='codex-deep' else self.config.ops.fixer).timeout_minutes*60+60:
                # No known exit means an orphan might still be running: keep its capacity reserved.
                item['phase']='held_running'
                self.escalate(item,at,'worker_unknown')
                self.notify('worker-unknown:'+item['finding']['fingerprint'],
                    '修复进程结果不明，需要人工核对：'+self.issue_link(item))
        self.persist()

    def deep_decision(self,item,task,at):
        """Accept bounded machine decisions; prose is never executable."""
        decision=journal.decision(task)
        if not isinstance(decision,dict): return False
        action=decision.get('action')
        if action not in ('suspend','configure'): return False
        from job_agent.service.settings import update_settings
        try:
            if action=='suspend':
                platform=item['finding']['platform']
                if platform in self.config.engine.platforms:
                    self.store.pause_platform(platform,'ops_deep_suspended')
                elif item['finding'].get('stage')!='diagnostic':
                    update_settings({'ops.auto_fix':False,'ops.auto_merge':False},confirm=True,
                                    actor='codex-deep',reason='deep_suspended',source='ops')
                    self.config.ops.auto_fix=False; self.config.ops.auto_merge=False
                else: raise ValueError('Unknown suspension scope')
                item.update(phase='resolved',verified_at=at,disposition='suspended')
            else:
                changes=decision.get('changes',{})
                allowed={'ops.gate.timeout_minutes','ops.reviewer.timeout_minutes','ops.deep_fixer.timeout_minutes'}
                if not changes or not isinstance(changes,dict) or set(changes)-allowed: raise ValueError('Unapproved configuration scope')
                changes=dict(changes)
                if 'ops.reviewer.timeout_minutes' in changes:
                    timeout=changes.pop('ops.reviewer.timeout_minutes')
                    changes['ops.reviewers']=[dict(r.model_dump(), timeout_minutes=timeout)
                        if r.lane in ('general','security') else r.model_dump()
                        for r in self.config.ops.reviewers]
                update_settings(changes,confirm=True,actor='codex-deep',reason='deep_configuration',source='ops')
                from job_agent.config import load_config
                self.config=load_config()
                self.local_checks.options=self.config.ops
                item.update(phase='verifying',deployed_at=at,verify_at=at+self.config.ops.verify_after_seconds)
            self.persist()
            return True
        except Exception:
            self.fail(item,at,'deep_decision_failed')
            return True

    def start_queue(self,at,*,deep=False):
        self.at=at
        options=self.config.ops.deep_fixer if deep else self.config.ops.fixer
        zone=ZoneInfo(self.config.engine.timezone)
        today=datetime.fromtimestamp(at,zone).date()
        used=sum(datetime.fromtimestamp(json.loads(r[0])['at'],zone).date()==today
            for r in self.store.connection.execute("SELECT summary FROM events WHERE source_key LIKE ?", ('ops-deep-attempt:%' if deep else 'ops-attempt:%',)))
        uncertain=sum(bool(i.get('uncertain_workers')) for i in self.data['items'].values())
        active=(sum(v.get('phase')=='repairing' for v in self.data.get('local_prs',{}).values()) if deep else self.local_active()+uncertain)+sum(i['phase'] in (('starting','fixing','held_running','merging','awaiting_deploy','deploying','verifying') if deep else ('starting','fixing','awaiting_pr','held_running','merging','awaiting_deploy','deploying','verifying'))
                   for i in self.data['items'].values())
        paused=self.store.paused_platforms()
        paused_verifications=[
            item['finding']['platform'] for item in self.data['items'].values()
            if item['phase']=='verifying' and at>=item['verify_at']
            and item['finding'].get('stage','diagnostic')=='diagnostic'
            and item['finding']['platform'] in paused
            and not item.get('uncertain_workers') and not item.get('breaker_recovery')
            and not item.get('restore_pending')
        ]
        for fp,item in list(self.data['items'].items()):
            if item.get('owner','auto-ops')!=('codex-deep' if deep else 'auto-ops'): continue
            if used>=options.max_daily or active-len(paused_verifications)>=options.max_concurrent: break
            if item['phase']!='queued' or not self.issue_verified(fp,item): continue
            platform=item['finding'].get('platform')
            if platform in paused_verifications: continue
            # A passive verification can yield only to an independent, unpaused platform.
            independent=platform in self.config.engine.platforms and platform not in paused
            if not independent and active>=options.max_concurrent: continue
            # A budget consumed by repeated process/PR failures also stops at two failed repairs.
            if item.get('deep_failures' if deep else 'failed_repairs',0)>=options.max_failed_repairs: continue
            item['attempts']+=1
            scope=item['issue_repository'].lower().replace('/','@')
            task=self.home/'ops'/'tasks'/f"issue-{scope}-{item['issue']}"/str(item['attempts'])
            task.mkdir(parents=True,mode=0o700)
            template=Path(__file__).with_name('task.md').read_text()
            text=template.format(issue=item['issue'],repository=self.config.ops.repository,task_dir=str(task),**item['finding'])
            if deep:
                history=json.dumps(item.get('history',[]),ensure_ascii=False)
                text=('Deep Codex session: stop and rethink the approach before editing. '
                      'Read ALL fingerprint history below, prior failed PRs and their review comments using gh. '
                      'First inspect any uncertain workers listed below and local_prs reservations in ops_state. '
                      'Until their exit/effect is positively verified, act as a read-only investigator; do not edit, '
                      'restart, kill, clear reservations, merge, deploy or repeat an external effect. '
                      'Do not patch indefinitely in a failed direction. Choose a different repair, a configuration change, '
                      'or suspend ONLY the affected platform/feature and explain why. '
                      'Do not change job direction, spend money, bypass login/risk, or send HR messages. '
                      'For configuration/suspension decisions write decision.json beside result.md. '
                      'Use {"action":"suspend"} for this fingerprint scope, or '
                      '{"action":"configure","changes":{...}} only for ops.gate.timeout_minutes, '
                      'ops.reviewer.timeout_minutes or ops.deep_fixer.timeout_minutes. '
                      'Explain evidence and scope in result.md; controller applies guarded settings. '
                      'Never merge/deploy or re-enable auto_merge yourself; controller verifies recovery first.\n'
                      +history+'\nUncertain workers (private metadata): '+json.dumps(item.get('uncertain_workers',[]))+'\n'+text+'\nRelated PR: '+str(item.get('pr','none'))+
                      '. If an open PR already fixes this Issue, update that branch instead of creating another. '
                      'If replacing a failed approach, close the superseded PR before opening a replacement.')
                item['deep_attempts']=item.get('deep_attempts',0)+1
            (task/'task.md').write_text(text)
            item.update(phase='starting',task=str(task),started_at=at,updated_at=at,worker_owner=item.get('owner','auto-ops'))
            with self.store.transaction():
                self.store.append_event({'at':at,'fingerprint':fp,'issue':item['issue']},source_key=('ops-deep-attempt:' if deep else 'ops-attempt:')+uuid.uuid4().hex)
                self.persist()
            try:
                item['pid']=self.fixer(task,fixer_command(options),Path(self.config.ops.repo_path).expanduser(),options.timeout_minutes*60)
                item['phase']='fixing'
            except Exception:
                # Popen may have launched before failing: reserve capacity until a result is observed.
                item['phase']='held_running'
                self.escalate(item,at,'worker_unknown')
                self.notify('launch-unknown:'+fp,'修复启动结果不明，需要人工核对：'+self.issue_link(item))
            self.persist(); used+=1; active+=1

    def evidence(self, pr):
        if self.config.ops.gate.mode == 'local':
            result=self.github.evidence(pr,local=True)
            from job_agent.ops.github import protected
            if any(protected(p,self.config.ops.protected_paths) for f in result[0]
                   for p in (f['filename'],f.get('previous_filename',f['filename']))):
                full=self.github.evidence(pr)
                result=(result[0],full[1],*result[2:])
            return result
        return self.github.evidence(pr)

    LOCAL_WORKER_PHASES = ('repairing', 'reserved', 'held_running')

    def local_active(self):
        return sum(v.get('phase') in self.LOCAL_WORKER_PHASES
                   for v in self.data.get('local_prs', {}).values())

    def local_receipt(self, number):
        receipt=self.data.get('local_prs',{}).get(str(number),{})
        return receipt if same_repository(receipt.get('repository'),self.config.ops.repository) else {}

    def archive_local_receipt(self, key, reason):
        receipt=self.data['local_prs'].pop(key)
        self.data.setdefault('local_pr_history',{}).setdefault(key,[]).append(
            dict(receipt,release_reason=reason))
        self.persist()

    def release_local_receipt(self, number, head):
        """An operator has checked the original task and confirmed the worker stopped."""
        key=str(number)
        receipt=self.data.get('local_prs',{}).get(key)
        if not receipt or receipt.get('head')!=head:
            raise ValueError('Local PR reservation changed or does not exist')
        if not receipt.get('repository_unverified') and receipt.get('phase') not in self.LOCAL_WORKER_PHASES:
            raise ValueError('Local PR reservation is not held')
        self.archive_local_receipt(key,'operator_verified_worker_stopped')

    def recover_local_receipts(self):
        for key,receipt in list(self.data.get('local_prs',{}).items()):
            if self.local_receipt(key): continue
            repository=receipt.get('repository')
            task=self.local_repair_task(key,receipt)
            if not repository and task:
                try:
                    with (task/'task.md').open() as prompt:
                        header=prompt.readline(1024)
                except OSError:
                    header=''
                match=re.match(r'Fix local CI for ([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+) PR #'
                               +re.escape(key)+r', head '+re.escape(receipt['head'])+r', branch ',header)
                if match:
                    repository=match[1]
                    receipt['repository']=repository
            if self.local_receipt(key):
                receipt.pop('repository_unverified',None)
                self.persist()
                continue

            active=receipt.get('phase') in self.LOCAL_WORKER_PHASES
            if active and task and receipt.get('started_at'):
                result=journal.result(self.store,task)
                if (result.get('finished_at') or 0)>=receipt['started_at']:
                    active=False
                    receipt.update(phase='halted',finished_at=result['finished_at'])
            if not active and (repository or not receipt.get('rounds')):
                self.archive_local_receipt(key,'independent_checks_required')
            else:
                receipt['repository_unverified']=True
                self.persist()

    def local_repair_rounds(self, key):
        repository=self.config.ops.repository
        history=self.data.get('local_pr_history',{}).get(key,[])
        return max((receipt.get('rounds',0) for receipt in history
                    if same_repository(receipt.get('repository'),repository)),default=0)

    def local_repair_task(self, key, receipt):
        head,base=receipt.get('head',''),receipt.get('base','')
        rounds=receipt.get('rounds',0)
        if (not key.isdecimal() or type(rounds) is not int or rounds<1
                or not all(re.fullmatch('[a-f0-9]{40}',sha) for sha in (head,base))):
            return None
        root=self.home/'ops'/'tasks'
        task=root/('pr-'+key)/(head+'-'+base)/f'pr-{key}-repair-{rounds}'
        if receipt.get('repository'):
            scope=receipt['repository'].lower().replace('/','@')
            parent=root/f'pr-{scope}-{key}'/(head+'-'+base)
            prefix=f'pr-{scope}-{key}-repair-{rounds}'
            candidate=Path(receipt.get('task') or '.')
            if candidate.parent==parent and re.fullmatch(re.escape(prefix)+r'(?:-[a-z0-9_]+)?',candidate.name):
                task=candidate
        if str(task)==receipt.get('task') and task.resolve().is_relative_to(root.resolve()):
            return task
        return None

    def local_pr_owned_elsewhere(self, number):
        repository=self.config.ops.repository
        for item in self.data['items'].values():
            if item.get('pr')!=number: continue
            if (item.get('owner') not in ('codex-deep','user')
                    and item.get('phase') not in ('held','merging','deploying')): continue
            scope=item.get('pr_repository') or item.get('issue_repository')
            # An unverifiable Issue or legacy repository must not revoke a PR reservation.
            if not scope or same_repository(scope,repository):
                return True
        return False

    def poll_local(self, prs, at):
        self.at=at
        self.recover_local_receipts()
        options=self.config.ops
        if not options.review_login:
            options.review_login=self.github.api('/user')['login']
        receipts=self.data.setdefault('local_prs', {})
        for listed in prs:
            if 'auto-ops' not in {v['name'] for v in listed.get('labels', [])}: continue
            key=str(listed['number'])
            if key in receipts and not self.local_receipt(key): continue
            pr=None
            with self.remote_step('local_pr'):
                candidate=self.github.pr(listed['number'])
                evidence=self.evidence(candidate)
                pr=candidate
            if pr is None: continue
            # Reuse all existing trust/path/size policy before executing PR tests.
            _, reason=merge_gate(pr, evidence, options)
            timer_prefix=options.repository.casefold()+':'+key+':'
            timer_key=timer_prefix+pr['head']['sha']+':'+reason
            timers=self.data.setdefault('gate_waits',{})
            if reason in ('ci_not_green','untrusted_or_stale_pr'):
                started=timers.setdefault(timer_key,at)
                if at-started>3600:
                    self.ops_failure('gate',reason,at,event_key=timer_key,pr=pr['number'])
            else:
                self.data['gate_waits']={k:v for k,v in timers.items() if not k.startswith(timer_prefix)}
            self.persist()
            if reason=='untrusted_or_stale_pr' and stale_base(pr, evidence[-1], options):
                if self.local_pr_owned_elsewhere(pr['number']): continue
                try: self.github.update_branch(pr)
                except Exception as error:
                    self.notify('update-branch:'+str(pr['number'])+':'+evidence[-1],
                        'auto-ops PR 落后 main 且自动更新失败（'+type(error).__name__+'），需要处理冲突：PR #'+str(pr['number']))
                continue
            if reason in ('untrusted_or_stale_pr', 'incomplete_files'): continue
            head=pr['head']['sha']; base=pr['base']['sha']
            if key not in receipts:
                receipts[key]={'rounds':self.local_repair_rounds(key),'repository':options.repository}
            receipt=receipts[key]
            receipt.pop('repository_unverified',None)
            if receipt.get('phase') in ('reserved', 'held_running', 'halted'):
                if receipt.get('phase') == 'reserved':
                    self.notify('local-interrupted:'+key, '本地检查/审查中断，保留容量并停止自动重试：PR #'+key)
                continue
            if receipt.get('phase') == 'repairing':
                result=journal.result(self.store, Path(receipt['task']))
                if not result.get('finished_at'):
                    if at-receipt['started_at'] > options.fixer.timeout_minutes*60+60:
                        receipt['phase']='held_running'; self.persist()
                        self.notify('local-worker:'+key, '本地 CI 修复结果不明，需要人工核对 PR #'+key)
                    continue
                if result.get('exit_code')!=0:
                    receipt['phase']='halted'; self.persist()
                    self.ops_failure('ci_repair','fixer_failed',at,event_key='local-failed:'+key+':'+head,pr=pr['number'])
                    continue
                receipt['phase']='waiting_head'
                receipt['finished_at']=at
                self.persist()
            if receipt.get('phase') == 'waiting_head' and receipt.get('head') == head:
                if at-receipt['finished_at']>3600:
                    receipt['phase']='halted'; self.persist()
                    self.notify('local-no-head:'+key, '本地 CI 修复没有产生新 head，需要人工核对 PR #'+key)
                continue
            active=self.local_active()+sum(i['phase'] in ('starting','fixing','held_running','merging','awaiting_deploy','deploying')
                                          for i in self.data['items'].values())
            if active>=options.fixer.max_concurrent: continue
            scope=options.repository.lower().replace('/','@')
            task=self.home/'ops'/'tasks'/f'pr-{scope}-{key}'/(head+'-'+base)
            task.mkdir(parents=True,exist_ok=True,mode=0o700)
            if receipt.get('head') != head:
                receipt.update(head=head, base=base, ci=None, review=None, phase='ready')
            elif receipt.get('base') != base:
                receipt.update(base=base, review=None)
            if receipt.get('ci') is None:
                receipt.update(phase='reserved', task=str(task)); self.persist()
                try: success=self.local_checks.ci(pr, task)
                except Exception as error:
                    receipt.update(ci=False, phase='halted', error=type(error).__name__)
                    self.persist()
                    self.notify('local-ci-infra:'+key+':'+head, '本地 CI 基础设施或状态发布失败，需人工核对 PR #'+key)
                    continue
                receipt.update(ci=success, phase='ready'); self.persist()
            if not receipt['ci']:
                if self.local_pr_owned_elsewhere(pr['number']): continue
                if not options.auto_fix: continue
                if receipt['rounds']>=2:
                    receipt['phase']='halted'; self.persist()
                    self.notify('user_action:local-exhausted:'+key, 'user_action：本地 CI 自动修复已满 2 轮，停止：PR #'+key)
                    continue
                zone=ZoneInfo(self.config.engine.timezone)
                today=datetime.fromtimestamp(at,zone).date()
                used=sum(datetime.fromtimestamp(json.loads(r[0])['at'],zone).date()==today
                    for r in self.store.connection.execute("SELECT summary FROM events WHERE source_key LIKE 'ops-attempt:%'"))
                if used>=options.fixer.max_daily: continue
                # Existing fixer owns the PR branch in its own worktree and pushes only this branch.
                receipt['rounds']+=1
                branch=pr['head'].get('ref','')
                if not re.fullmatch(r'[A-Za-z0-9_./-]+',branch):
                    receipt['phase']='halted'; self.persist(); continue
                prefix=f"pr-{scope}-{key}-repair-{receipt['rounds']}-"
                repair=Path(tempfile.mkdtemp(prefix=prefix,dir=task))
                (repair/'task.md').write_text(
                    f"Fix local CI for {options.repository} PR #{key}, head {head}, branch {branch}. "
                    f"The current directory is an isolated detached worktree pinned to {head}; never edit the main checkout. "
                    "First read skills/job-agent-ops/SKILL.md; stop and report if missing. "
                    "Production ~/.job-agent is read-only; do not modify config, databases or launchd. "
                    "Do not send applications, HR messages or notifications, expose private data, or bypass protected-path policy. "
                    f"Read CI log at {task/'ci.log'}. Use a temporary JOB_AGENT_HOME and JOB_AGENT_TESTING=1. "
                    "Run python3 scripts/ci-checks.py. Commit and push HEAD only to the named PR branch; "
                    "do not force push, merge, deploy, touch production data, use paid APIs. "
                    f"Write result.md and DONE in {repair}. Preserve all unrelated changes.")
                receipt.update(phase='reserved', task=str(repair), started_at=at)
                with self.store.transaction():
                    self.store.append_event({'at':at,'pr':pr['number'],'head':head},source_key='ops-attempt:'+uuid.uuid4().hex)
                    self.persist()
                try:
                    checkout=self.local_checks.prepare_repair(pr, repair)
                    receipt['checkout']=str(checkout)
                    self.persist()
                    receipt['pid']=self.fixer(repair,fixer_command(options.fixer),checkout,options.fixer.timeout_minutes*60)
                    receipt['phase']='repairing'
                except Exception:
                    receipt['phase']='held_running'
                    self.notify('local-launch:'+key, '本地 CI 修复启动结果不明，需要人工核对 PR #'+key)
                self.persist(); continue
            from job_agent.ops.review import policy_id, BlockingFindingsError
            reviewed=False
            for reviewer in options.reviewers:
                if not reviewer.enabled: continue
                lane = reviewer.lane
                name = reviewer.name
                field = 'review' if name == 'general' else name + '_review'
                try:
                    policy = policy_id(options, reviewer)
                except (OSError, ValueError):
                    receipt.update(phase='halted', review_error='policy_unavailable')
                    self.notify('user_action:review-policy:'+key, 'user_action：审查策略不可读，停止合并 PR #'+key)
                    self.persist()
                    break
                policies = receipt.setdefault('review_policies', {})
                binding = head + ':' + base + ':' + policy
                if policies.get(name) != binding:
                    receipt[field] = None
                if receipt.get(field) is not None:
                    continue
                receipt['phase']='reserved'; self.persist()
                try:
                    self.local_checks.review(pr, task, reviewer=reviewer)
                    reviewed=True
                    receipt[field]='completed'
                except Exception as error:
                    receipt[field]='failed'
                    if not reviewer.required and not isinstance(error, BlockingFindingsError):
                        try:
                            from job_agent.ops.review import marker, latest, important
                            comments = self.github.api(f"issues/{pr['number']}/comments?per_page=100", pages=True)
                            prior = latest(comments, options.review_login, lane, policy,
                                           base=base, reviewer=name)
                            carried = [f for f in prior['findings'] if important(f)] if prior else []
                            self.github.api(f"issues/{pr['number']}/comments", method='POST', data={'body':
                                marker(head, base, lane, policy, carried, reviewer=name, status='skipped')
                                + '\nOptional reviewer skipped: ' + type(error).__name__})
                            receipt[field]='skipped'
                        except Exception:
                            pass  # Unpublished skip is not a completed receipt.
                    receipt[field+'_error']=type(error).__name__
                    (task/(name+'-review.log')).write_text(json.dumps({
                        'head':head,'base':base,'policy':policy,'reviewer':name,
                        'status':receipt[field],'error':type(error).__name__})+'\n')
                    if receipt[field]=='failed':
                        self.notify('user_action:local-review-'+name+':'+key+':'+head+':'+base+':'+policy,
                                    name+' 审查失败/超时/不可用；不会放行 PR #'+key)
                        receipt['incident_recorded']=True
                policies[name] = binding
                receipt['phase']='ready'
                self.persist()
            if reviewed and self.current_gate(pr)[0]:
                receipt['last_success_at']=at
                self.persist()

    def current_gate(self, pr):
        ok, reason = merge_gate(pr, self.evidence(pr), self.config.ops)
        if not ok or self.config.ops.gate.mode != 'local':
            return ok, reason
        # A previous GitHub success must never mask a current local failed attempt.
        from job_agent.ops.review import policy_id
        receipt = self.local_receipt(pr['number'])
        for reviewer in self.config.ops.reviewers:
            if not reviewer.enabled: continue
            name = reviewer.name
            field = 'review' if name == 'general' else name + '_review'
            binding = pr['head']['sha'] + ':' + pr['base']['sha'] + ':' + policy_id(self.config.ops, reviewer)
            allowed = ('completed',) if reviewer.required else ('completed', 'skipped')
            if (receipt.get(field) not in allowed
                    or receipt.get('review_policies', {}).get(name) != binding):
                return False, 'local_' + name + '_review_not_completed'
        return True, 'ready'

    def deployment_writers_idle(self, item):
        # A deployment snapshots and may restore the database. Recheck at every
        # attempt, including a retry after daily has freed its lock.
        return (not self.local_active()
                and not any(other.get('uncertain_workers') for other in self.data['items'].values())
                and not any(other is not item and other['phase'] in
                            ('starting','fixing','held_running','merging','awaiting_deploy','deploying')
                            for other in self.data['items'].values()))

    def merge_provenance(self, item, phase):
        """A pinned PR alone is not evidence that a merge was ever authorized."""
        intent=item.get('mutation_intent')
        repository=self.config.ops.repository
        if intent:
            if (intent.get('action') != 'merge' or intent.get('pr') != item.get('pr')
                    or intent.get('head') != item.get('head') or intent.get('gate') != 'ready'
                    or not same_repository(intent.get('repository'), repository)):
                return None
            return intent.get('base')
        # Legacy controllers persisted the gate/head before entering merging;
        # after interruption the mutation-unknown receipt is the durable witness.
        marker='mutation-unknown:'+str(item.get('pr'))
        legacy=phase == 'merging' or any(marker in i.get('sources', {})
                    and i.get('finding',{}).get('stage') == 'mutation-unknown'
                    and i.get('finding',{}).get('reason_code') == 'worker_unknown'
                    for i in self.data['items'].values())
        receipt=self.local_receipt(item.get('pr'))
        if legacy and item.get('gate') == 'ready' and receipt.get('head') == item.get('head'):
            return receipt.get('base')
        return None

    def release_evidence(self, sha, main):
        """Adopt only the current immutable runtime with a successful deployment receipt.

        This also recognizes manual deploy.py releases, without synthesizing health
        from the absence of errors or trusting an old controller-only receipt.
        """
        evidence=journal.successful_current_deployment(self.home)
        if evidence is None: return None
        revision=evidence['sha']
        repo=Path(self.config.ops.repo_path).expanduser()
        def git(*args):
            return subprocess.run(['git', *args], cwd=repo, text=True, capture_output=True,
                                  timeout=30, check=True).stdout.strip()
        origin=git('remote','get-url','origin')
        identity=re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+?)(?:\.git)?',origin)
        if not identity or not same_repository(identity[1], self.config.ops.repository): return None
        try:
            git('merge-base','--is-ancestor',sha,revision)
            git('merge-base','--is-ancestor',revision,main)
        except subprocess.CalledProcessError:
            return None  # Missing objects or non-ancestry cannot establish a release.
        return evidence

    def reconcile_release(self, item, sha, *, uncertain=False):
        ref=self.github.api('git/ref/heads/main')
        main=ref.get('object',{}).get('sha') if isinstance(ref,dict) else None
        if not re.fullmatch('[a-f0-9]{40}',main or ''):
            raise GitHubRemoteError('invalid_main_ref')
        evidence=self.release_evidence(sha, main)
        if evidence:
            self.data['last_deployment']=evidence
            item.update(phase='verifying', deployed_at=evidence['deployed_at'],
                        verify_at=evidence['deployed_at']+self.config.ops.verify_after_seconds,
                        released_sha=evidence['sha'], reconciliation='healthy_release_adopted')
        elif uncertain or main != sha:
            item.update(phase='held', reconciliation='release_verification_required')
        else:
            item.update(phase='awaiting_deploy', reconciliation='merge_confirmed')
        self.persist()

    def reconcile_mutation(self, fp, item):
        phase=item['phase']
        intent=item.get('mutation_intent', {})
        if phase == 'deploying' or intent.get('action') == 'deploy' or item.get('merge_sha'):
            if phase == 'deploying':
                item['mutation_intent']={**intent,'action':'deploy'}
            item['phase']='held'
            sha=item.get('merge_sha')
            confirmed=item.get('confirmed_merge',{})
            deploy_intent=(intent.get('action') == 'deploy' and intent.get('sha') == sha
                    and intent.get('pr') == item.get('pr')
                    and same_repository(intent.get('repository'), self.config.ops.repository))
            known_merge=(confirmed.get('sha') == sha and confirmed.get('pr') == item.get('pr')
                    and confirmed.get('head') == item.get('head')
                    and same_repository(confirmed.get('repository'), self.config.ops.repository))
            if (self.issue_verified(fp,item) and re.fullmatch('[a-f0-9]{40}', sha or '')
                    and (deploy_intent or known_merge)):
                self.reconcile_release(item,sha,uncertain=True)
            return
        base=self.merge_provenance(item,phase)
        if phase == 'merging': item['phase']='held'
        item['reconciliation']='merge_evidence_required'
        number, head = item.get('pr'), item.get('head')
        identity = item.get('pr_identity', {})
        repository = self.config.ops.repository
        if (not re.fullmatch('[a-f0-9]{40}', base or '')
                or not self.issue_verified(fp, item) or type(number) is not int
                or not re.fullmatch('[a-f0-9]{40}', head or '')
                or identity.get('number') != number
                or not same_repository(identity.get('repository'), repository)
                or not same_repository(item.get('pr_repository'), repository)):
            return
        pr = self.github.pr(number)
        if (pr.get('number') != number or pr.get('head', {}).get('sha') != head
                or not same_repository((pr.get('head', {}).get('repo') or {}).get('full_name'), repository)
                or not same_repository((pr.get('base', {}).get('repo') or {}).get('full_name'), repository)
                or pr.get('base', {}).get('ref') != 'main'
                or pr.get('author_association') not in ('OWNER','MEMBER','COLLABORATOR')
                or 'auto-ops' not in {label['name'] for label in pr.get('labels', [])}
                or not re.search(r'(?i)\b(?:closes|fixes|resolves)\s+#'+str(item['issue'])+r'\b', pr.get('body') or '')):
            return
        sha = pr.get('merge_commit_sha')
        if pr.get('merged') is not True or not re.fullmatch('[a-f0-9]{40}', sha or ''): return
        ancestry=self.github.api(f'compare/{base}...{sha}')
        if (not isinstance(ancestry,dict) or ancestry.get('status') not in ('ahead','identical')
                or ancestry.get('merge_base_commit',{}).get('sha') != base): return
        item['confirmed_merge']=dict(repository=repository,pr=number,head=head,base=base,sha=sha)
        self.record_merge(item, sha, self.at)
        self.reconcile_release(item,sha)

    def retire_delivery_diagnostics(self, at):
        """Retire proven audit-only queued work, preserving pauses and issue receipts.

        Normal assign_issues closes only verified canonical issues. Persist local
        retirement first so remote outages cannot launch a spurious repair; an
        unclosed issue remains pending for the existing trusted closure path.
        """
        from job_agent.ops.delivery_evidence import eligible
        self.at=at
        retired=eligible(self.store,self.config,self.home,self.data,at)
        for fp in retired:
            self.data['items'][fp].update(phase='resolved',verified_at=at,
                reconciliation='historical_delivery_bookkeeping',issue_closed=False)
        if retired: self.persist()
        return len(retired)

    def reconcile_uncertain(self, at):
        """Caller holds controller lock. Only GETs; never launch, merge or deploy."""
        self.at = at
        self.begin_pass()
        before={fp:i.get('phase') for fp,i in self.data['items'].items()}
        with self.remote_step('reconcile_issues'):
            self.assign_issues(create=False, reconcile_only=True)
        for fp, item in list(self.data['items'].items()):
            if item['phase'] in ('held', 'merging', 'deploying'):
                with self.remote_step('reconcile_pr', item):
                    self.reconcile_mutation(fp, item)
        self.data['last_remote_pass']=self.pass_result()
        self.persist()
        return {**self.pass_result(), 'advanced':sum(i.get('phase') != before.get(fp) and i.get('phase') != 'held'
                    for fp,i in self.data['items'].items())}

    def poll_prs(self,at):
        self.at=at
        prs=None
        with self.remote_step('list_prs'):
            prs=self.github.prs()
        if self.config.ops.gate.mode == 'local':
            with self.remote_step('local_prs'):
                if prs is not None: self.poll_local(prs, at)
        for fp,item in list(self.data['items'].items()):
            with self.remote_step('track_pr', item):
                phase=item['phase']
                if item.get('owner')=='user' or not self.issue_verified(fp,item): continue
                if phase == 'awaiting_deploy':
                    self.reconcile_release(item,item['merge_sha'])
                    if item['phase'] == 'awaiting_deploy' and self.deployment_writers_idle(item):
                        self.perform_deploy(item, item['merge_sha'], at)
                    continue
                if phase in ('merging','deploying','held'):
                    self.reconcile_mutation(fp, item)
                    continue
                if phase not in ('fixing','awaiting_pr') or prs is None: continue
                number=item.get('issue')
                matches=[p for p in prs if 'auto-ops' in {l['name'] for l in p.get('labels',[])}
                    and re.search(r'(?i)\b(?:closes|fixes|resolves)\s+#'+str(number)+r'\b',p.get('body') or '')]
                if len(matches)!=1:
                    if phase=='awaiting_pr' and at-item['updated_at']>3600: self.fail(item,at,'no_unique_pr')
                    continue
                if phase=='fixing': continue  # Do not merge while Codex may still be changing the branch.
                pr=self.github.pr(matches[0]['number'])
                item.update(pr=pr['number'],pr_repository=self.config.ops.repository)
                repository=((pr.get('base') or {}).get('repo') or {}).get('full_name')
                if repository == self.config.ops.repository and pr['number'] == matches[0]['number']:
                    item['pr_identity']={'repository':repository,'number':pr['number']}
                else:
                    item.pop('pr_identity',None)
                from job_agent.ops.github import protected
                files=self.evidence(pr)[0]
                high_risk=any(protected(p,self.config.ops.protected_paths) for f in files
                              for p in (f['filename'],f.get('previous_filename',f['filename'])))
                if high_risk and item.get('owner')!='codex-deep':
                    item['phase']='queued'; self.escalate(item,at,'protected_path')
                    continue
                ok,reason=self.current_gate(pr)
                item['gate']=reason
                if reason in ('protected_path','change_size'):
                    item.update(pr=pr['number'])
                    if item.get('owner')!='codex-deep':
                        item['phase']='queued'
                        self.escalate(item,at,reason)
                if not ok:
                    timers=item.setdefault('gate_since',{})
                    started=timers.setdefault(reason,at)
                    if reason in ('ci_not_green','untrusted_or_stale_pr') and at-started>3600:
                        self.ops_failure('gate',reason,at,event_key='gate:'+str(pr['number'])+':'+reason+':'+pr['head']['sha'],pr=pr['number'])
                    continue
                item.pop('gate_since',None)
                if not self.config.ops.auto_merge and not self.recovery_allowed(item): continue
                if not self.deployment_writers_idle(item): continue
                # Refresh the complete evidence immediately before mutation; SHA is pinned by GitHub PUT.
                fresh=self.github.pr(pr['number'])
                if (fresh['head']['sha']!=pr['head']['sha']
                        or fresh['base']['sha']!=pr['base']['sha']): continue
                ok,reason=self.current_gate(fresh)
                if not ok: continue
                if self.recovery_allowed(item):
                    self.data['breaker']['recovery_attempted']=True
                    item['breaker_recovery']=True
                    item['recovery_for']=self.data['breaker']['sha']
                item['mutation_intent'] = dict(action='merge', repository=self.config.ops.repository,
                    pr=fresh['number'], head=fresh['head']['sha'], base=fresh['base']['sha'], gate=reason)
                item.update(phase='merging',pr=fresh['number'],head=fresh['head']['sha']); self.persist()
                result=self.github.merge(fresh)
                if not result.get('merged') or not re.fullmatch(r'[a-f0-9]{40}',result.get('sha','')):
                    item['phase']='held'; self.notify('merge-failed:'+str(pr['number']),'合并未确认，需要人工核对。')
                else: self.perform_deploy(item,result['sha'],at)
                self.persist()
        self.persist()

    def recovery_allowed(self,item):
        return (item.get('owner')=='codex-deep' and self.config.ops.deploy
                and self.data.get('breaker',{}).get('status')=='applied'
                and item.get('merge_sha')==self.data['breaker'].get('sha')
                and not self.data['breaker'].get('recovery_attempted'))

    def record_merge(self, item, sha, at):
        if self.recovery_allowed(item):
            self.data['breaker']['recovery_attempted']=True
            item['breaker_recovery']=True
            item['recovery_for']=self.data['breaker']['sha']
        history = self.data.setdefault('auto_merges', {})
        history.setdefault(sha, dict(merged_at=at, pr=item.get('pr'), issue=item.get('issue')))
        item['merge_sha'] = sha
        self.persist()

    def deployment_failure(self, item, at, reason):
        self.circuit_breaker(at)
        sha = item.get('merge_sha')
        history = self.data.setdefault('auto_merges', {})
        if sha in history:
            history[sha].update(failed_at=at, failure=reason)
            self.persist()
        self.circuit_breaker(at)

    def circuit_breaker(self, at):
        history = self.data.setdefault('auto_merges', {})
        # Adopt in-flight records written by the pre-breaker controller.
        for item in list(self.data['items'].values()):
            sha = item.get('merge_sha')
            if sha and sha not in history and (item.get('deployed_at') or item.get('last_failure') == 'deployment_failed'):
                row = dict(merged_at=item.get('deployed_at', item.get('updated_at', at)), pr=item.get('pr'), issue=item.get('issue'))
                if item.get('last_failure') in ('deployment_failed', 'reason_persisted'):
                    row.update(failure=item['last_failure'], failed_at=item.get('updated_at', at))
                history[sha] = row
        pending = self.data.get('breaker', {})
        handled = self.data.setdefault('breaker_handled', [])
        failures = [(sha, row) for sha, row in history.items()
                    if (0 <= at-row['merged_at'] <= 7*86400
                        or pending.get('status') == 'pending' and pending.get('sha') == sha) and row.get('failure')
                    and sha not in handled]
        if not failures:
            return
        # In-memory false also prevents mutation if the protected settings write fails.
        self.config.ops.auto_merge = False
        sha, failure = failures[0]
        from job_agent.service.settings import update_settings
        try:
            result = update_settings({'ops.auto_merge': False}, confirm=True,
                actor='auto-ops', reason='circuit_breaker:'+failure['failure']+':'+sha,
                source='ops')
        except Exception as error:
            self.data['breaker'] = dict(status='pending', sha=sha, reason=failure['failure'], error=type(error).__name__)
            self.notify('user_action:breaker-write:'+sha,
                        'user_action：自动熔断写配置失败，本轮禁止自动合并；请手动关闭 ops.auto_merge 并检查配置历史。')
        else:
            handled.extend(key for key, _ in failures)
            self.data['breaker'] = dict(status='applied', sha=sha,reason=failure['failure'],
                                       at=at, history_id=result.get('history_id'))
            self.notify('user_action:breaker:'+sha,
                'user_action：近 7 天自动合并的 PR 部署失败或复查原因码仍在，已关闭 ops.auto_merge。'
                '原因：'+failure['failure']+'；PR #'+str(failure.get('pr'))+
                '。后续只开 Issue/PR，由 codex-deep 修复并验证后恢复。')
        self.persist()

    def perform_deploy(self,item,sha,at):
        self.at=at
        self.record_merge(item, sha, at)
        if not self.config.ops.deploy:
            item.update(phase='merged', merge_sha=sha)
            self.notify('deploy-disabled:'+sha, 'PR 已合并；ops.deploy 关闭，等待负责人部署。')
            self.persist()
            return
        item['mutation_intent'] = {**item.get('mutation_intent', {}), 'action': 'deploy',
            'repository': self.config.ops.repository, 'pr': item.get('pr'), 'sha': sha}
        item.update(phase='deploying',merge_sha=sha); self.persist()
        # deploy.py can atomically restore the database after failure. Never keep
        # a connection to the old inode across deployment/rollback.
        path=self.store.path
        dry_run=bool(self.store.connection.execute('SELECT dry_run FROM store_mode WHERE id=1').fetchone()[0])
        self.store.close()
        error_type=None
        result=None
        try:
            result=self.deployer(self.config,sha)
        except Exception as error:
            error_type=type(error).__name__
        finally:
            reopened=type(self.store)(path,dry_run=dry_run)
            self.store.connection=reopened.connection
        if result == {'status':'deferred','reason':'daily_busy'}:
            item['phase']='awaiting_deploy'
            self.persist()
            return
        if error_type:
            item.update(phase='held',last_failure='deployment_failed')
            if item.get('owner')=='codex-deep': self.fail(item,at,'deploy_failed')
            else: self.escalate(item,at,'deploy_failed')
            self.deployment_failure(item, max(at,time.time()), 'deployment_failed')
            self.notify('deploy-failed:'+sha,'部署失败或未能确认；deploy.py 的事务负责回滚。请核对运行版本及健康状态；错误类型：'+error_type)
        else:
            # Deployment can take 15+ minutes. Observation starts after it actually completes.
            completed=max(at,time.time())
            self.data['last_deployment'] = dict(sha=sha, deployed_at=completed, health='healthy')
            item.update(phase='deployed',deployed_at=completed)
            self.persist()
            item.update(phase='verifying',verify_at=completed+self.config.ops.verify_after_seconds)
            self.notify('deployed:'+sha,'已部署，10 分钟后检查对应原因码：'+self.issue_link(item))
        self.persist()

    def verify(self,at):
        self.at=at
        for item in list(self.data['items'].values()):
            if item['phase']!='verifying' or at<item['verify_at']: continue
            config=self.config.model_copy(deep=True)
            config.ops.rules.reason_daily_count=1
            report=collect(self.store,config,self.home,at,since=item['deployed_at'])
            report['run_id']='ops_verify:'+uuid.uuid4().hex
            self.store.save_run('ops_check',report)
            finding=item['finding']; platform=finding['platform']
            still=any(p['reason_code']==finding['reason_code'] and p['platform']==platform for p in report['problems'])
            if finding.get('stage','diagnostic')!='diagnostic':
                still|=item.get('last_seen',0)>item['deployed_at']
            if still:
                self.deployment_failure(item, at, 'reason_persisted')
                self.fail(item,at,'reason_persisted'); continue
            # Missing traffic is not a successful repair. Require fresh successful evidence.
            monitor=(self.store.latest_run('monitor') or {}).get('platforms',{})
            fresh=any((epoch(v.get('last_success_at')) or 0)>item['deployed_at'] for p,v in monitor.items()
                      if platform=='all' or p==platform)
            if finding['reason_code'] in ('no_attempt','zero_success','coverage_gap'):
                fresh=False  # A clean monitor poll cannot prove application coverage was repaired.
            for d in self.store.list_deliveries():
                if d['status']=='sent' and (epoch(d['created_at']) or 0)>item['deployed_at']:
                    job=self.store.get_job(d['job_id'])
                    fresh|=bool(job and (platform=='all' or job['platform']==platform))
            if finding.get('stage','diagnostic')!='diagnostic':
                success=self.local_receipt(item.get('pr')).get('last_success_at',0)
                fresh=success>item['deployed_at']
                if finding['reason_code'] in ('deploy_failed','deployment_failed'):
                    receipt=self.data.get('last_deployment',{})
                    fresh=receipt.get('health')=='healthy' and receipt.get('deployed_at',0)>=item['deployed_at']
            if fresh:
                item['phase']='resolved'; item['verified_at']=at
                if item.get('breaker_recovery'):
                    if self.data.get('breaker',{}).get('sha')!=item.get('recovery_for'):
                        item['phase']='verifying'; continue
                    from job_agent.service.settings import update_settings
                    try:
                        update_settings({'ops.auto_merge':True},confirm=True,actor='codex-deep',
                                        reason='verified_breaker_recovery',source='ops')
                    except Exception:
                        item.update(phase='verifying',restore_pending=True)
                        continue
                    self.config.ops.auto_merge=True
                    self.data['breaker']['status']='recovered'
                self.notify('resolved:'+finding['fingerprint']+':'+str(item['attempts']),
                    '修复后已有新成功证据，原因码未再出现：'+self.issue_link(item))
            else:
                self.notify('no-evidence:'+finding['fingerprint'],'部署后尚无新成功证据，继续观察：'+self.issue_link(item))
        self.persist()

    def retry_suspensions(self):
        for item in list(self.data['items'].values()):
            if not item.get('suspend_pending'): continue
            self.config.ops.auto_fix=False; self.config.ops.auto_merge=False
            from job_agent.service.settings import update_settings
            try:
                update_settings({'ops.auto_fix':False,'ops.auto_merge':False},confirm=True,
                                actor='codex-deep',reason='deep_exhausted',source='ops')
            except Exception: continue
            item.pop('suspend_pending',None)
        self.persist()

    def tick(self,at,report=None):
        self.begin_pass()
        self.at=at
        self.circuit_breaker(at)
        self.retry_suspensions()
        for item in list(self.data['items'].values()):
            if 'owner' not in item:
                item['owner']='codex-deep' if item.get('failed_repairs',0)>=2 or item.get('phase') in ('held','held_running','halted') else 'auto-ops'
                if item['phase']=='halted' and item['owner']=='codex-deep': item['phase']='queued'
        for key,receipt in list(self.data.get('local_prs',{}).items()):
            if not self.local_receipt(key): continue
            fields={'review','security_review','cross_review'} | {
                ('review' if name=='general' else name+'_review')
                for name in receipt.get('review_policies',{})}
            if any(receipt.get(field)=='failed' for field in fields) and not receipt.get('incident_recorded'):
                self.ops_failure('review','review_failed',at,event_key='legacy-review:'+key+':'+receipt.get('head',''),pr=int(key))
                receipt['incident_recorded']=True
        if report: self.discover(report,at)
        self.retire_delivery_diagnostics(at)
        self.reconcile_fixers(at)
        self.verify(at)
        try:
            if self.config.ops.repository:
                with self.remote_step('assign_issues'):
                    self.assign_issues(create=self.config.ops.auto_fix)
            if (self.config.ops.auto_fix or self.config.ops.auto_merge or
                    any(i['phase']=='awaiting_deploy' for i in self.data['items'].values()) or
                    (self.config.ops.enabled and self.config.ops.gate.mode=='local'
                     and self.config.ops.repository and self.config.ops.repo_path)):
                with self.remote_step('track_prs'):
                    self.poll_prs(at)
            if self.config.ops.auto_fix:
                self.start_queue(at,deep=True)
                self.start_queue(at)
            self.data['last_remote_pass']=self.pass_result()
            self.persist()
        finally:
            if self.config.ops.enabled and self.config.ops.linear.enabled:
                from job_agent.ops.linear import sync_best_effort
                sync_best_effort(self, at)
        return self.data


def poll(store,config,home,at,*,controller=None):
    try:
        return _poll(store, config, home, at, controller=controller)
    finally:
        # A failed render/upload cannot interrupt or undo the control loop.
        try:
            from job_agent.service.dashboard_publish import refresh
            refresh(config, now=datetime.fromtimestamp(at, ZoneInfo(config.engine.timezone)))
        except Exception:
            pass


def _poll(store,config,home,at,*,controller=None):
    if not config.ops.enabled: return {'status':'disabled'}
    data=state(store)
    local=datetime.fromtimestamp(at,ZoneInfo(config.engine.timezone))
    report=None
    deferred_slots=[]
    for kind,times in [('check',config.ops.check_times),('reply',config.ops.reply_times)]:
        for slot in times:
            key=local.date().isoformat()+':'+kind+':'+slot
            if kind=='reply' and not config.ops.replies: continue
            if local.strftime('%H:%M')<slot or key in data['slots']: continue
            # One durable transaction makes slots and their reports/notification intents atomic.
            from job_agent.notify import SEND_BUDGET_SECONDS
            from job_agent.store.notifications import notification_sender
            with ExitStack() as guards:
                if kind=='check' and config.notify.enabled:
                    # Only account registration needs sender ownership before the data transaction.
                    # Catch acquisition timeout alone; check/DB failures must still propagate.
                    try:
                        guards.enter_context(notification_sender(time.monotonic()+SEND_BUDGET_SECONDS+5,store))
                    except TimeoutError:
                        logging.getLogger(__name__).warning('ops scheduled check deferred reason_code=notification_sender_busy slot=%s', slot)
                        deferred_slots.append(key)
                        continue
                with store.transaction():
                    if kind=='check': report=run_check(store,config,home,at)
                    else: reminder(store,config,at)
                    data['items']=state(store).get('items',{})
                    data['slots'][key]=at
                    # Keep 14 days of schedule receipts, not an ever-growing state document.
                    data['slots']={k:v for k,v in data['slots'].items() if at-v<14*86400}
                    save(store,data)
    control=controller or Controller(store,config,home)
    control.data=state(store)
    if report is None:
        report=store.latest_run('ops_check')
    control.tick(at,report)
    result={**control.pass_result(), 'items':len(control.data['items'])}
    if deferred_slots:
        result.update(status='partial', deferred_slots=deferred_slots)
    return result
