"""Bounded gh adapter and fail-closed head/base-bound merge policy."""
import base64
from fnmatch import fnmatchcase
import json
from pathlib import PurePosixPath
import re
import subprocess
import time

from job_agent.ops.review import important, latest as review_latest, policy_id


class GitHubRemoteError(RuntimeError):
    """Transport or malformed remote evidence, without private response text."""


class GitHubCommandError(subprocess.CalledProcessError):
    """Only bounded metadata is exposed to the ops CLI."""

    def __init__(self, error, method, endpoint):
        super().__init__(error.returncode, 'gh api')
        parts=endpoint.partition('?')[0].strip('/').split('/')
        resource=parts[0]
        if resource=='issues' and len(parts)>1:
            resource={'labels':'issue_labels','comments':'issue_comments'}.get(parts[-1],'issue')
        self.resource=resource if resource in (
            'user','labels','issues','issue','issue_labels','issue_comments','pulls','commits','statuses','git'
        ) else 'other'
        self.method=method if method in ('GET','POST','PUT','PATCH','DELETE') else 'other'
        match=re.search(r'\(HTTP ([1-5][0-9]{2})\)\s*$', error.stderr or '')
        self.http_status=match[1] if match else 'unknown'


class GitHub:
    def __init__(self, repository, *, runner=subprocess.run):
        self.repo=repository; self.runner=runner; self._labels_ready=False

    def api(self, endpoint, *, method='GET', data=None, pages=False):
        command=['gh','api','user' if endpoint == '/user' else f'repos/{self.repo}/{endpoint}']
        if pages: command+=['--paginate','--slurp']
        if method!='GET': command+=['--method',method]
        if data is not None: command+=['--input','-']
        for attempt in range(3):
            try:
                result=self.runner(command,input=json.dumps(data) if data is not None else None,
                    text=True,capture_output=True,timeout=60,check=True)
                break
            except subprocess.CalledProcessError as error:
                # Only a read with a transport EOF is safe to replay. A mutation's
                # remote effect is unknown even when its response was lost.
                eof=re.search(r'(?:^|[\s:])(?:unexpected )?EOF\s*$',error.stderr or '')
                if method!='GET' or data is not None or not eof or attempt==2:
                    raise GitHubCommandError(error,method,endpoint) from None
                time.sleep(attempt+1)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise GitHubRemoteError(type(error).__name__) from None
        try:
            value=json.loads(result.stdout)
        except (ValueError, TypeError):
            raise GitHubRemoteError('invalid_json') from None
        if not isinstance(value,(dict,list)) or (pages and (not isinstance(value,list)
                or any(not isinstance(page,list) for page in value))):
            raise GitHubRemoteError('invalid_shape')
        return [v for page in value for v in page] if pages else value

    def issues(self):
        return [i for i in self.api('issues?state=all&labels=auto-ops&per_page=100',pages=True) if 'pull_request' not in i]

    def ensure_labels(self):
        if self._labels_ready: return
        existing={label['name'] for label in self.api('labels?per_page=100',pages=True)}
        for name,color in (('auto-ops','0366d6'),('needs-deep','5319e7'),('needs-user','d93f0b')):
            if name not in existing:
                self.api('labels',method='POST',data={'name':name,'color':color})
        self._labels_ready=True

    def create_issue(self, finding, run_id):
        self.ensure_labels()
        body=(f"<!-- job-agent-ops:{finding['fingerprint']} -->\n"
              f"原因码: `{finding['reason_code']}`\n平台: `{finding['platform']}`\n"
              f"次数: {finding['count']}\nrun_id: `{run_id}`\n代码位置: `{finding['location']}`\n\n"
              '日志摘录（结构化字段白名单；原文已丢弃）:\n```json\n'+json.dumps(finding,ensure_ascii=False)+'\n```\n'
              '仅代码修复；不得重试不明投递、绕过风控或代替用户回复。')
        return self.api('issues',method='POST',data={
            'title':f"[auto-ops] {finding['platform']}: {finding['reason_code']}",
            'body':body,'labels':['auto-ops']+({'codex-deep':['needs-deep'],'user':['needs-user']}.get(finding.get('owner'),[]))})

    def incident_labels(self,number,owner,*,known_labels=None):
        owner_labels={'codex-deep':['needs-deep'],'user':['needs-user']}.get(owner,[])
        if isinstance(known_labels,list) and all(isinstance(v,dict) and isinstance(v.get('name'),str) for v in known_labels):
            names=[v['name'] for v in known_labels]
            expected=set(names)-{'needs-deep','needs-user','needs-claude'} | {'auto-ops',*owner_labels}
            if set(names)==expected:
                return  # The authenticated Issue listing already proves this is a no-op.
        self.ensure_labels()
        labels=self.api(f'issues/{number}/labels')
        keep=[v['name'] for v in labels if v['name'] not in ('needs-deep','needs-user','needs-claude')]
        desired=list(dict.fromkeys(keep+['auto-ops']+({'codex-deep':['needs-deep'],'user':['needs-user']}.get(owner,[]))))
        if sorted(v['name'] for v in labels)!=sorted(desired):
            self.api(f'issues/{number}/labels',method='PUT',data={'labels':desired})

    def close_issue(self,number):
        return self.api(f'issues/{number}',method='PATCH',data={'state':'closed'})

    def reopen_issue(self,number):
        return self.api(f'issues/{number}',method='PATCH',data={'state':'open'})

    def issue(self, number):
        return self.api(f'issues/{number}')

    def prs(self):
        return self.api('pulls?state=open&base=main&per_page=100',pages=True)

    def pr(self, number):
        return self.api(f'pulls/{number}')

    def evidence(self, pr, *, local=False):
        n=pr['number']; sha=pr['head']['sha']
        files=self.api(f'pulls/{n}/files?per_page=100',pages=True)
        if len(files)!=pr.get('changed_files'): raise GitHubRemoteError('incomplete_files')
        checks={'total_count':0,'check_runs':[]} if local else self.api(f'commits/{sha}/check-runs?per_page=100')
        if checks.get('total_count',0)>len(checks.get('check_runs',[])):
            raise GitHubRemoteError('incomplete_checks')
        comments=self.api(f'issues/{n}/comments?per_page=100',pages=True)
        reviews=self.api(f'pulls/{n}/reviews?per_page=100',pages=True)
        statuses=self.api(f'commits/{sha}/status')
        if local:
            # The combined status omits creator; the local gate must know who posted job-agent/local-ci.
            statuses={**statuses,'sha':statuses.get('sha',sha),
                      'statuses':self.api(f'commits/{sha}/statuses?per_page=100',pages=True)}
        base=self.api('git/ref/heads/main')['object']['sha']
        return files,checks['check_runs'],comments,reviews,statuses,base

    def update_branch(self, pr):
        # GitHub refuses if the head moved since we looked, so this never overwrites new work.
        return self.api(f"pulls/{pr['number']}/update-branch",method='PUT',
            data={'expected_head_sha':pr['head']['sha']})

    def merge(self, pr):
        return self.api(f"pulls/{pr['number']}/merge",method='PUT',
            data={'sha':pr['head']['sha'],'merge_method':'squash'})


def protected(path, patterns):
    if not isinstance(path,str) or path.startswith('/') or '..' in PurePosixPath(path).parts:
        return True
    return any((path==p.rstrip('/') or path.startswith(p) if p.endswith('/') else fnmatchcase(path,p))
               for p in patterns)


def review_result(body, head, base):
    match=re.match(r'\A<!-- job-agent-review-result:([A-Za-z0-9+/=]{1,100000}) -->',body)
    if not match: return None
    try:
        data=json.loads(base64.b64decode(match[1],validate=True))
        if not isinstance(data, dict): return None
        if data.get('version')!=1 or data.get('head')!=head or data.get('base')!=base:
            return None
        findings=data['findings']
        if not isinstance(findings,list) or len(findings)>30: return None
        for f in findings:
            if (not isinstance(f,dict) or set(f) not in ({'priority','path','line','title','detail'}, {'priority','path','line','title','detail','category'})
                    or ('category' in f and f['category'] not in ('important','nit','pre_existing'))
                    or type(f['priority']) is not int or f['priority'] not in (1,2,3)
                    or type(f['line']) is not int or f['line']<1
                    or any(not isinstance(f[k],str) or not f[k] for k in ('path','title','detail'))):
                return None
        return findings
    except (ValueError,KeyError,TypeError): return None


def same_repository(left, right):
    return (isinstance(left,str) and isinstance(right,str) and bool(left)
            and left.casefold()==right.casefold())


def trusted(pr, options):
    head=pr.get('head',{}); target=pr.get('base',{})
    return not ('auto-ops' not in {l['name'] for l in pr.get('labels',[])} or pr.get('draft')
            or pr.get('state')!='open' or target.get('ref')!='main'
            or not same_repository((head.get('repo') or {}).get('full_name'),options.repository)
            or not same_repository((target.get('repo') or {}).get('full_name'),options.repository)
            or pr.get('author_association') not in ('OWNER','MEMBER','COLLABORATOR'))


def stale_base(pr, base, options):
    """A trusted PR whose only problem is that main moved on: safe to update, not to merge."""
    return trusted(pr, options) and pr.get('base',{}).get('sha')!=base and pr.get('mergeable') is not False


def merge_gate(pr, evidence, options):
    files,checks,comments,reviews,statuses,base=evidence
    head=pr.get('head',{}); target=pr.get('base',{})
    if (not trusted(pr, options)
            or target.get('sha')!=base or pr.get('mergeable') is not True
            or pr.get('mergeable_state') not in ('clean','unstable')):
        return False,'untrusted_or_stale_pr'
    if not files or len(files)!=pr.get('changed_files'):
        return False,'incomplete_files'
    high_risk=any(protected(p,options.protected_paths) for f in files
                  for p in (f['filename'],f.get('previous_filename',f['filename'])))
    required_lanes={r.lane for r in options.reviewers if r.enabled and r.required}
    if high_risk and (options.gate.mode!='local' or not {'general','security','cross'} <= required_lanes):
        return False,'protected_path'
    size=sum(f.get('additions',0)+f.get('deletions',0) for f in files)
    if size>options.max_changed_lines or pr.get('additions',0)+pr.get('deletions',0)!=size:
        return False,'change_size'
    paths = {p for f in files for p in (f['filename'], f.get('previous_filename', f['filename']))}
    if ((high_risk or any(p.startswith('mcp/job_agent/') for p in paths))
            and not any(f['filename'].startswith('mcp/tests/')
                        and f.get('status') != 'removed' and f.get('additions', 0) > 0 for f in files)):
        return False, 'missing_regression_test'
    if options.gate.mode == 'local':
        if statuses.get('sha') != head['sha']:
            return False, 'stale_local_ci'
        local = [s for s in statuses.get('statuses', []) if s.get('context') == 'job-agent/local-ci']
        if not local: return False, 'missing_ci'
        latest_status = max(local, key=lambda s: s.get('id', 0))
        if (latest_status.get('state') != 'success' or not options.review_login
                or latest_status.get('creator', {}).get('login') != options.review_login):
            return False, 'ci_not_green'
    else:
        # Keep latest check for each context; all contexts must pass, even optional ones.
        latest={}
        for c in checks:
            if c.get('head_sha')!=head['sha']: return False,'stale_check'
            key=c['name']
            if c.get('id',0)>latest.get(key,{}).get('id',-1): latest[key]=c
        if not set(options.required_checks)<=set(latest): return False,'missing_ci'
        if any(c.get('status')!='completed' or c.get('conclusion')!='success'
               or c.get('app',{}).get('slug')!='github-actions' for c in latest.values()):
            return False,'ci_not_green'
        if statuses.get('sha')!=head['sha'] or statuses.get('total_count',0)>len(statuses.get('statuses',[])):
            return False,'incomplete_statuses'
        if statuses.get('statuses') and statuses.get('state')!='success': return False,'status_not_green'
    if high_risk:
        latest_checks={}
        for check in checks:
            if check.get('head_sha')!=head['sha']: return False,'stale_check'
            if check.get('id',0)>latest_checks.get(check['name'],{}).get('id',-1): latest_checks[check['name']]=check
        if not set(options.required_checks)<=set(latest_checks): return False,'missing_ci'
        if any(c.get('status')!='completed' or c.get('conclusion')!='success'
               or c.get('app',{}).get('slug')!='github-actions' for c in latest_checks.values()):
            return False,'ci_not_green'
        latest_statuses={}
        for entry in statuses.get('statuses',[]):
            context=entry.get('context')
            if entry.get('id',0)>latest_statuses.get(context,{}).get('id',-1): latest_statuses[context]=entry
        if any(entry.get('state')!='success' for entry in latest_statuses.values()):
            return False,'ci_not_green'
    latest_reviews={}
    for r in reviews:
        if r.get('state') in ('APPROVED','CHANGES_REQUESTED','DISMISSED'):
            latest_reviews[r['user']['login']]=r
    if any(r['state']=='CHANGES_REQUESTED' for r in latest_reviews.values()): return False,'changes_requested'
    if options.gate.mode == 'local':
        for reviewer in options.reviewers:
            if not reviewer.enabled: continue
            lane = reviewer.lane
            try:
                policy = policy_id(options, reviewer)
            except (OSError, ValueError):
                return False, 'review_policy_unavailable'
            result = review_latest(comments, options.review_login, lane, policy, head=head['sha'], base=base, reviewer=reviewer.name)
            name = 'model' if reviewer.name == 'general' else reviewer.name
            if result is None:
                return False, 'missing_' + name + '_review'
            if any(f['path'] not in paths for f in result['findings']):
                return False, 'invalid_' + name + '_review'
            if any(important(f) for f in result['findings']):
                return False, 'blocking_' + name + '_review'
            if result['status'] == 'skipped' and reviewer.required:
                return False, 'missing_' + name + '_review'
        return True, 'ready'
    results=[review_result(c.get('body',''),head['sha'],base) for c in comments
             if (c.get('user',{}).get('login') == options.review_login and bool(options.review_login)
                 if options.gate.mode == 'local' else
                 c.get('user',{}).get('login')==options.review_bot and c.get('user',{}).get('type')=='Bot')]
    results=[r for r in results if r is not None]
    if not results: return False,'missing_model_review'
    if any(important(f) for r in results for f in r): return False,'blocking_model_review'
    return True,'ready'
