"""Durable, serialized local automation. External ambiguities are held, never retried blindly."""
from contextlib import contextmanager, nullcontext
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
from zoneinfo import ZoneInfo
from job_agent.ops.check import collect, render, read_json, epoch
from job_agent.ops.github import GitHub, merge_gate, stale_base
from job_agent.store import ops as journal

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
            try: result=sender(channel,entry['title'],entry['body'],durable=False)
            except Exception: result={'success':False,'error_code':'transport'}
            store.notification_result(entry['id'],result.get('success',False),
                result.get('error_code',''),next_retry_at=time.time()+300)


def run_check(store, config, home, at, *, push=True):
    report=collect(store,config,home,at)
    local=datetime.fromtimestamp(at,ZoneInfo(config.engine.timezone))
    if local.strftime('%H:%M')>=config.ops.rules.zero_success_after:
        from job_agent.ops.replies import funnel
        report['funnel']=funnel(store,config,at)
    report['run_id']='ops_check:'+uuid.uuid4().hex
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
    if run(['git','remote','get-url','origin']).stdout.strip().removesuffix('.git').split('github.com')[-1].lstrip('/:')!=config.ops.repository:
        raise ValueError('Repository identity mismatch')
    run(['git','fetch','origin','main'])
    if run(['git','rev-parse','origin/main']).stdout.strip()!=merge_sha:
        raise ValueError('main advanced; human deployment review required')
    run(['git','merge','--ff-only','origin/main'])
    result=run([sys.executable,'scripts/deploy.py','--revision',merge_sha,'--health-timeout','900'],timeout=1800)
    data=json.loads(result.stdout)
    if data.get('status')!='deployed' or data.get('commit')!=merge_sha or not data.get('health'):
        raise ValueError('Deployment health not confirmed')
    return data


class Controller:
    def __init__(self,store,config,home,*,github=None,fixer=launch_fixer,deployer=deploy_main,local_checks=None):
        self.store=store; self.config=config; self.home=Path(home)
        self.github=github or GitHub(config.ops.repository)
        self.fixer=fixer; self.deployer=deployer
        self.data=state(store)
        from job_agent.ops.local import LocalChecks
        self.local_checks=local_checks or LocalChecks(self.github, config.ops)

    def persist(self): save(self.store,self.data)

    def notify(self,key,text, *, topic='ops'):
        enqueue(self.store,self.config,key,'job-agent 自动运维',text,topic=topic)

    def fail(self, item, at, reason):
        item['failed_repairs']=item.get('failed_repairs',0)+1
        item.update(last_failure=reason,phase='queued',updated_at=at)
        item.pop('task',None); item.pop('pr',None)
        if item['failed_repairs']>=self.config.ops.fixer.max_failed_repairs:
            item['phase']='halted'
            self.notify('halt:'+item['finding']['fingerprint'],
                '这个问题自动修不好：'+item['finding']['reason_code']+'\n'+self.issue_link(item),topic='user_action')
        self.persist()

    def issue_link(self,item):
        number=item.get('issue')
        return f'https://github.com/{self.config.ops.repository}/issues/{int(number)}' if number else '尚未建立 Issue'

    def discover(self,report,at):
        if report.get('run_id') and self.data.get('last_report')==report['run_id']:
            return
        self.data['last_report']=report.get('run_id')
        for f in report['problems']:
            fp=f['fingerprint']
            if f.get('user_required'):
                self.notify('user:'+fp,'需要本人处理：'+f['reason_code']+'；请按运维手册操作，系统不会绕过登录或风控。',topic='user_action')
                continue
            if fp not in self.data['items']:
                self.data['items'][fp]=dict(finding=f,phase='queued',failed_repairs=0,attempts=0,created_at=at,run_id=report.get('run_id',''))
            elif (self.data['items'][fp]['phase']=='resolved'
                  and f.get('last_seen',at)>self.data['items'][fp].get('verified_at',0)):
                # Recurrence retains the repair budget; it must not get a fresh two attempts.
                self.fail(self.data['items'][fp],at,'recurrence')
        self.persist()

    def assign_issues(self):
        open_issues=self.github.issues()
        by_fp={}
        for issue in open_issues:
            match=re.search(r'<!-- job-agent-ops:([a-f0-9]{24}) -->',issue.get('body') or '')
            if match: by_fp.setdefault(match[1],[]).append(issue)
        for fp,item in self.data['items'].items():
            if item['phase'] not in ('queued','issue_pending'): continue
            existing=by_fp.get(fp,[])
            if len(existing)>1:
                item['phase']='held'; self.notify('duplicate:'+fp,'发现重复运维 Issue，需要人工合并。'); continue
            if existing:
                item['issue']=existing[0]['number']; item['phase']='queued'
            elif item['phase']=='issue_pending':
                item['phase']='held'
                self.notify('issue-unknown:'+fp,'创建 Issue 的结果不明，需要人工核对；不会重复开单。')
            else:
                item['phase']='issue_pending'; self.persist()
                issue=self.github.create_issue(item['finding'],item.get('run_id',''))
                item['issue']=int(issue['number']); item['phase']='queued'
        self.persist()

    def reconcile_fixers(self,at):
        _CHILDREN[:]=[c for c in _CHILDREN if c.poll() is None]
        for item in self.data['items'].values():
            if item['phase'] not in ('fixing','starting'): continue
            task=Path(item['task'])
            result=journal.result(self.store,task)
            if result.get('finished_at'):
                if result.get('exit_code')==0:
                    item['phase']='awaiting_pr'; item['updated_at']=at
                else: self.fail(item,at,'fixer_failed')
            elif at-item['started_at']>self.config.ops.fixer.timeout_minutes*60+60:
                # No known exit means an orphan might still be running: keep its capacity reserved.
                item['phase']='held_running'
                self.notify('worker-unknown:'+item['finding']['fingerprint'],
                    '修复进程结果不明，需要人工核对：'+self.issue_link(item))
        self.persist()

    def start_queue(self,at):
        options=self.config.ops.fixer
        zone=ZoneInfo(self.config.engine.timezone)
        today=datetime.fromtimestamp(at,zone).date()
        used=sum(datetime.fromtimestamp(json.loads(r[0])['at'],zone).date()==today
            for r in self.store.connection.execute("SELECT summary FROM events WHERE source_key LIKE 'ops-attempt:%'"))
        active=self.local_active()+sum(i['phase'] in ('starting','fixing','awaiting_pr','held_running','merging','deploying','verifying')
                   for i in self.data['items'].values())
        for fp,item in self.data['items'].items():
            if used>=options.max_daily or active>=options.max_concurrent: break
            if item['phase']!='queued' or not item.get('issue'): continue
            # A budget consumed by repeated process/PR failures also stops at two failed repairs.
            if item['failed_repairs']>=options.max_failed_repairs: continue
            item['attempts']+=1
            task=self.home/'ops'/'tasks'/str(item['issue'])/str(item['attempts'])
            task.mkdir(parents=True,mode=0o700)
            template=Path(__file__).with_name('task.md').read_text()
            text=template.format(issue=item['issue'],repository=self.config.ops.repository,task_dir=str(task),**item['finding'])
            (task/'task.md').write_text(text)
            item.update(phase='starting',task=str(task),started_at=at,updated_at=at)
            with self.store.transaction():
                self.store.append_event({'at':at,'fingerprint':fp,'issue':item['issue']},source_key='ops-attempt:'+uuid.uuid4().hex)
                self.persist()
            try:
                item['pid']=self.fixer(task,options.command,Path(self.config.ops.repo_path).expanduser(),options.timeout_minutes*60)
                item['phase']='fixing'
            except Exception:
                # Popen may have launched before failing: reserve capacity until a result is observed.
                item['phase']='held_running'
                self.notify('launch-unknown:'+fp,'修复启动结果不明，需要人工核对：'+self.issue_link(item))
            self.persist(); used+=1; active+=1

    def evidence(self, pr):
        if self.config.ops.gate.mode == 'local':
            return self.github.evidence(pr, local=True)
        return self.github.evidence(pr)

    def local_active(self):
        return sum(v.get('phase') in ('repairing', 'reserved', 'held_running')
                   for v in self.data.get('local_prs', {}).values())

    def poll_local(self, prs, at):
        options=self.config.ops
        if not options.reviewer.login:
            options.reviewer.login=self.github.api('/user')['login']
        receipts=self.data.setdefault('local_prs', {})
        for listed in prs:
            if 'auto-ops' not in {v['name'] for v in listed.get('labels', [])}: continue
            pr=self.github.pr(listed['number'])
            evidence=self.evidence(pr)
            # Reuse all existing trust/path/size policy before executing PR tests.
            _, reason=merge_gate(pr, evidence, options)
            if reason=='untrusted_or_stale_pr' and stale_base(pr, evidence[-1], options):
                try: self.github.update_branch(pr)
                except Exception as error:
                    self.notify('update-branch:'+str(pr['number'])+':'+evidence[-1],
                        'auto-ops PR 落后 main 且自动更新失败（'+type(error).__name__+'），需要处理冲突：PR #'+str(pr['number']))
                continue
            if reason in ('untrusted_or_stale_pr', 'incomplete_files'): continue
            key=str(pr['number']); head=pr['head']['sha']; base=pr['base']['sha']
            receipt=receipts.setdefault(key, {'rounds':0})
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
                receipt['phase']='waiting_head'
                receipt['finished_at']=at
                self.persist()
            if receipt.get('phase') == 'waiting_head' and receipt.get('head') == head:
                if at-receipt['finished_at']>3600:
                    receipt['phase']='halted'; self.persist()
                    self.notify('local-no-head:'+key, '本地 CI 修复没有产生新 head，需要人工核对 PR #'+key)
                continue
            active=self.local_active()+sum(i['phase'] in ('starting','fixing','held_running','merging','deploying')
                                          for i in self.data['items'].values())
            if active>=options.fixer.max_concurrent: continue
            task=self.home/'ops'/'tasks'/('pr-'+key)/(head+'-'+base)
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
                if not options.auto_fix: continue
                if receipt['rounds']>=3:
                    receipt['phase']='halted'; self.persist()
                    self.notify('user_action:local-exhausted:'+key, 'user_action：本地 CI 自动修复已满 3 轮，停止：PR #'+key)
                    continue
                zone=ZoneInfo(self.config.engine.timezone)
                today=datetime.fromtimestamp(at,zone).date()
                used=sum(datetime.fromtimestamp(json.loads(r[0])['at'],zone).date()==today
                    for r in self.store.connection.execute("SELECT summary FROM events WHERE source_key LIKE 'ops-attempt:%'"))
                if used>=options.fixer.max_daily: continue
                # Existing fixer owns the PR branch in its own worktree and pushes only this branch.
                receipt['rounds']+=1
                repair=task/('pr-'+key+'-repair-'+str(receipt['rounds'])); repair.mkdir(mode=0o700)
                branch=pr['head'].get('ref','')
                if not re.fullmatch(r'[A-Za-z0-9_./-]+',branch):
                    receipt['phase']='halted'; self.persist(); continue
                (repair/'task.md').write_text(
                    f"Fix local CI for {options.repository} PR #{key}, head {head}, branch {branch}. "
                    f"The current directory is an isolated detached worktree pinned to {head}; never edit the main checkout. "
                    "First read skills/job-agent-ops/SKILL.md; stop and report if missing. "
                    "Production ~/.job-agent is read-only; do not modify config, databases or launchd. "
                    "Do not send applications, HR messages or notifications, expose private data, or bypass protected-path policy. "
                    f"Read CI log at {task/'ci.log'}. Use a temporary JOB_AGENT_HOME and JOB_AGENT_TESTING=1. "
                    "Run python3 scripts/ci-checks.py. Commit and push HEAD only to the named PR branch; "
                    "do not force push, merge, deploy, touch production data, use paid APIs or Claude CLI. "
                    f"Write result.md and DONE in {repair}. Preserve all unrelated changes.")
                receipt.update(phase='reserved', task=str(repair), started_at=at)
                with self.store.transaction():
                    self.store.append_event({'at':at,'pr':pr['number'],'head':head},source_key='ops-attempt:'+uuid.uuid4().hex)
                    self.persist()
                try:
                    checkout=self.local_checks.prepare_repair(pr, repair)
                    receipt['checkout']=str(checkout)
                    self.persist()
                    receipt['pid']=self.fixer(repair,options.fixer.command,checkout,options.fixer.timeout_minutes*60)
                    receipt['phase']='repairing'
                except Exception:
                    receipt['phase']='held_running'
                    self.notify('local-launch:'+key, '本地 CI 修复启动结果不明，需要人工核对 PR #'+key)
                self.persist(); continue
            from job_agent.ops.review import policy_id
            lanes = ('general', 'security', *(('cross',) if options.cross_reviewer.enabled else ()))
            for lane in lanes:
                field = 'review' if lane == 'general' else lane + '_review'
                try:
                    policy = policy_id(options, lane)
                except (OSError, ValueError):
                    receipt.update(phase='halted', review_error='policy_unavailable')
                    self.notify('user_action:review-policy:'+key, 'user_action：审查策略不可读，停止合并 PR #'+key)
                    self.persist()
                    break
                policies = receipt.setdefault('review_policies', {})
                binding = head + ':' + base + ':' + policy
                if policies.get(lane) != binding:
                    receipt[field] = None
                if receipt.get(field) is not None:
                    continue
                receipt['phase']='reserved'; self.persist()
                try:
                    if lane == 'general': self.local_checks.review(pr, task)
                    else: self.local_checks.review(pr, task, lane=lane)
                    receipt[field]='completed'
                except Exception as error:
                    receipt[field]='failed'
                    receipt[field+'_error']=type(error).__name__
                    (task/(lane+'-review.log')).write_text(json.dumps({
                        'head':head,'base':base,'error':type(error).__name__})+'\n')
                    self.notify('user_action:local-'+lane+':'+key+':'+head+':'+base+':'+policy,
                                'user_action：'+lane+' 审查失败/超时/不可用；不会放行 PR #'+key)
                policies[lane] = binding
                receipt['phase']='ready'; self.persist()

    def current_gate(self, pr):
        ok, reason = merge_gate(pr, self.evidence(pr), self.config.ops)
        if not ok or self.config.ops.gate.mode != 'local':
            return ok, reason
        # A previous GitHub success must never mask a current local failed attempt.
        from job_agent.ops.review import policy_id
        receipt = self.data.get('local_prs', {}).get(str(pr['number']), {})
        for lane in ('general', 'security', *(('cross',) if self.config.ops.cross_reviewer.enabled else ())):
            field = 'review' if lane == 'general' else lane + '_review'
            binding = pr['head']['sha'] + ':' + pr['base']['sha'] + ':' + policy_id(self.config.ops, lane)
            if (receipt.get(field) != 'completed'
                    or receipt.get('review_policies', {}).get(lane) != binding):
                return False, 'local_' + lane + '_review_not_completed'
        return True, 'ready'

    def poll_prs(self,at):
        prs=self.github.prs()
        if self.config.ops.gate.mode == 'local':
            self.poll_local(prs, at)
        for item in self.data['items'].values():
            phase=item['phase']
            if phase in ('merging','deploying'):
                # Reconcile a lost merge response without issuing a second merge or deployment.
                pr=self.github.pr(item['pr'])
                if (phase=='merging' and pr.get('merged') and pr.get('merge_commit_sha')
                        and pr.get('head',{}).get('sha')==item.get('head')):
                    self.perform_deploy(item,pr['merge_commit_sha'],at)
                else:
                    item['phase']='held'
                    self.notify('mutation-unknown:'+str(item['pr']),'合并/部署结果不明，需要人工核对：'+self.issue_link(item))
                continue
            if phase not in ('fixing','awaiting_pr'): continue
            number=item.get('issue')
            matches=[p for p in prs if 'auto-ops' in {l['name'] for l in p.get('labels',[])}
                and re.search(r'(?i)\b(?:closes|fixes|resolves)\s+#'+str(number)+r'\b',p.get('body') or '')]
            if len(matches)!=1:
                if phase=='awaiting_pr' and at-item['updated_at']>3600: self.fail(item,at,'no_unique_pr')
                continue
            if phase=='fixing': continue  # Do not merge while Codex may still be changing the branch.
            pr=self.github.pr(matches[0]['number'])
            ok,reason=self.current_gate(pr)
            item['gate']=reason
            if reason in ('protected_path','change_size'):
                item.update(phase='held',pr=pr['number'])
                self.notify('manual-pr:'+str(pr['number']),'auto-ops PR 需要 Claude 审查：'+reason+f"；PR #{pr['number']}")
            if not ok or not self.config.ops.auto_merge:
                if at-item.get('updated_at',at)>3600:
                    self.notify('gate:'+str(pr['number'])+':'+reason,'运维 PR 尚未满足自动合并条件：'+reason+f"；PR #{pr['number']}")
                continue
            if self.local_active(): continue
            if any(other is not item and other['phase'] in ('starting','fixing','held_running','deploying')
                   for other in self.data['items'].values()):
                continue  # Quiesce all ops writers before deploy.py snapshots/restores the database.
            # Refresh the complete evidence immediately before mutation; SHA is pinned by GitHub PUT.
            fresh=self.github.pr(pr['number'])
            if fresh['head']['sha']!=pr['head']['sha']: continue
            ok,reason=self.current_gate(fresh)
            if not ok: continue
            item.update(phase='merging',pr=pr['number'],head=pr['head']['sha']); self.persist()
            result=self.github.merge(pr)
            if not result.get('merged') or not re.fullmatch(r'[a-f0-9]{40}',result.get('sha','')):
                item['phase']='held'; self.notify('merge-failed:'+str(pr['number']),'合并未确认，需要人工核对。')
            else: self.perform_deploy(item,result['sha'],at)
            self.persist()
        self.persist()

    def record_merge(self, item, sha, at):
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
        for item in self.data['items'].values():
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
            self.data['breaker'] = dict(status='applied', reason=failure['failure'],
                                       at=at, history_id=result.get('history_id'))
            self.notify('user_action:breaker:'+sha,
                'user_action：近 7 天自动合并的 PR 部署失败或复查原因码仍在，已关闭 ops.auto_merge。'
                '原因：'+failure['failure']+'；PR #'+str(failure.get('pr'))+
                '。后续只开 Issue/PR，等待 Claude 审查后手动重新开启。')
        self.persist()

    def perform_deploy(self,item,sha,at):
        self.record_merge(item, sha, at)
        if not self.config.ops.deploy:
            item.update(phase='merged', merge_sha=sha)
            self.notify('deploy-disabled:'+sha, 'PR 已合并；ops.deploy 关闭，等待负责人部署。')
            self.persist()
            return
        item.update(phase='deploying',merge_sha=sha); self.persist()
        # deploy.py can atomically restore the database after failure. Never keep
        # a connection to the old inode across deployment/rollback.
        path=self.store.path
        dry_run=bool(self.store.connection.execute('SELECT dry_run FROM store_mode WHERE id=1').fetchone()[0])
        self.store.close()
        error_type=None
        try:
            self.deployer(self.config,sha)
        except Exception as error:
            error_type=type(error).__name__
        finally:
            reopened=type(self.store)(path,dry_run=dry_run)
            self.store.connection=reopened.connection
        if error_type:
            item.update(phase='held',last_failure='deployment_failed')
            self.deployment_failure(item, max(at,time.time()), 'deployment_failed')
            self.notify('deploy-failed:'+sha,'部署失败或未能确认；deploy.py 的事务负责回滚。请核对运行版本及健康状态；错误类型：'+error_type)
        else:
            # Deployment can take 15+ minutes. Observation starts after it actually completes.
            completed=max(at,time.time())
            self.data['last_deployment'] = dict(sha=sha, deployed_at=completed, health='healthy')
            item.update(phase='verifying',deployed_at=completed,verify_at=completed+self.config.ops.verify_after_seconds)
            self.notify('deployed:'+sha,'已部署，10 分钟后检查对应原因码：'+self.issue_link(item))
        self.persist()

    def verify(self,at):
        for item in self.data['items'].values():
            if item['phase']!='verifying' or at<item['verify_at']: continue
            config=self.config.model_copy(deep=True)
            config.ops.rules.reason_daily_count=1
            report=collect(self.store,config,self.home,at,since=item['deployed_at'])
            report['run_id']='ops_verify:'+uuid.uuid4().hex
            self.store.save_run('ops_check',report)
            finding=item['finding']; platform=finding['platform']
            still=any(p['reason_code']==finding['reason_code'] and p['platform']==platform for p in report['problems'])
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
            if fresh:
                item['phase']='resolved'; item['verified_at']=at
                self.notify('resolved:'+finding['fingerprint']+':'+str(item['attempts']),
                    '修复后已有新成功证据，原因码未再出现：'+self.issue_link(item))
            else:
                self.notify('no-evidence:'+finding['fingerprint'],'部署后尚无新成功证据，继续观察：'+self.issue_link(item))
        self.persist()

    def tick(self,at,report=None):
        self.circuit_breaker(at)
        if report: self.discover(report,at)
        self.reconcile_fixers(at)
        self.verify(at)
        if self.config.ops.auto_fix:
            self.assign_issues()
        if (self.config.ops.auto_fix or self.config.ops.auto_merge or
                (self.config.ops.enabled and self.config.ops.gate.mode=='local'
                 and self.config.ops.repository and self.config.ops.repo_path)):
            self.poll_prs(at)
        if self.config.ops.auto_fix:
            self.start_queue(at)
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
    for kind,times in [('check',config.ops.check_times),('reply',config.ops.reply_times)]:
        for slot in times:
            key=local.date().isoformat()+':'+kind+':'+slot
            if kind=='reply' and not config.ops.replies: continue
            if local.strftime('%H:%M')<slot or key in data['slots']: continue
            # One durable transaction makes slots and their reports/notification intents atomic.
            with store.transaction():
                if kind=='check': report=run_check(store,config,home,at)
                else: reminder(store,config,at)
                data['slots'][key]=at
                # Keep 14 days of schedule receipts, not an ever-growing state document.
                data['slots']={k:v for k,v in data['slots'].items() if at-v<14*86400}
                save(store,data)
    control=controller or Controller(store,config,home)
    control.data=state(store)
    if report is None:
        report=store.latest_run('ops_check')
    control.tick(at,report)
    return {'status':'completed','items':len(control.data['items'])}
