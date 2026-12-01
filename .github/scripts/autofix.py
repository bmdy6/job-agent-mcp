"""Trusted PR controller. No PR code, hooks, tests or model commands are executed."""
import base64
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_review as review
from review_contract import read_result, trusted_author

BOT = 'github-actions[bot]'
MAX_ROUNDS = 3
SHA = re.compile(r'[0-9a-f]{40}')
INSTRUCTIONS = (Path(__file__).parents[1] / 'autofix-prompt.md').read_text()


def ledger_body(value):
    encoded = base64.b64encode(json.dumps(value, sort_keys=True).encode()).decode()
    return f'<!-- job-agent-autofix:{encoded} -->\nAutomatic repair round {value["round"]}: {value["state"]}. Head `{value["head"]}`.\nHuman review and normal CI remain required.'


def read_ledger(comments):
    rows = []
    for comment in comments:
        if comment.get('user', {}).get('login') != BOT:
            continue
        body = comment.get('body', '')
        if not body.startswith('<!-- job-agent-autofix:'):
            continue
        match = re.match(r'\A<!-- job-agent-autofix:([A-Za-z0-9+/=]+) -->', body)
        if not match or len(match[1]) > 2000:
            raise ValueError('invalid repair ledger')
        value = json.loads(base64.b64decode(match[1], validate=True))
        if (type(value.get('round')) is not int or not 1 <= value['round'] <= MAX_ROUNDS
                or not SHA.fullmatch(value.get('head', ''))
                or value.get('state') not in ('reserved', 'pushed')
                or (value['state'] == 'pushed' and not SHA.fullmatch(value.get('output', '')))):
            raise ValueError('invalid repair reservation')
        rows.append((comment['id'], value))
    rows.sort(key=lambda item: item[1]['round'])
    if [value['round'] for _, value in rows] != list(range(1, len(rows)+1)):
        raise ValueError('noncontiguous or duplicate repair rounds')
    return rows


def allowed_path(path):
    p = PurePosixPath(path)
    return (str(p) == path and '..' not in p.parts and not p.is_absolute()
            and bool(re.fullmatch(r'[A-Za-z0-9_./-]+', path))
            and ((path.startswith('mcp/job_agent/') and path.endswith(('.py', '.js', '.md', '.txt', '.json', '.yaml')))
                 or (path.startswith('mcp/tests/') and path.endswith('.py'))
                 or (path.startswith('docs/') and path.endswith('.md'))
                 or (path.startswith('examples/') and path.endswith('.py'))
                 or path in {'README.md', 'README.zh-CN.md', 'config.example.yaml',
                             'greeting-facts.example.yaml', 'greeting-templates.example.yaml', 'qa.example.yaml'}))


def validate_changes(text, files):
    value = json.loads(text)
    if not isinstance(value, dict) or set(value) != {'changes'}:
        raise ValueError('expected changes object')
    changes = value['changes']
    if not isinstance(changes, list) or not 1 <= len(changes) <= 8:
        raise ValueError('empty or excessive changes')
    paths, size = set(), 0
    for item in changes:
        if not isinstance(item, dict) or set(item) != {'path', 'content'}:
            raise ValueError('invalid change fields')
        path, content = item['path'], item['content']
        if not isinstance(path, str) or not allowed_path(path) or path in paths:
            raise ValueError('unsafe or duplicate output path')
        new_test = re.fullmatch(r'mcp/tests/test_[A-Za-z0-9_]+_regression\.py', path)
        if path not in files and not new_test:
            raise ValueError('source not supplied to model')
        if not isinstance(content, str) or not content.strip() or '\0' in content or content == files.get(path):
            raise ValueError('invalid or unchanged file content')
        size += len(content.encode('utf-8'))
        if size > 120000:
            raise ValueError('replacement size exceeded')
        paths.add(path)
    return changes


def job_log(url, token):
    """GitHub logs redirect to signed storage; never forward Authorization there."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer '+token,
                                                 'Accept': 'application/vnd.github+json'})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
            return response.read(24000).decode('utf-8', errors='replace')
    except urllib.error.HTTPError as error:
        if error.code not in (301, 302, 303, 307, 308):
            raise
        location = error.headers.get('Location', '')
        parsed = urllib.parse.urlsplit(location)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('unsafe log redirect')
        with urllib.request.urlopen(location, timeout=30) as response:
            # Only the tail is needed; bound the download rather than reading an
            # arbitrary log into memory. Oversized logs are explicitly unavailable.
            raw = response.read(2000001)
            if len(raw) > 2000000:
                return 'CI log exceeds evidence budget; inspect the linked CI run manually.'
            return raw[-24000:].decode('utf-8', errors='replace')


class Controller:
    def __init__(self, repo, token, number, default, *, api=review.http_json,
                 git=review.git, model_key='', logs=job_log):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or type(number) is not int or number < 1:
            raise ValueError('invalid PR identity')
        self.repo, self.token, self.number, self.default = repo, token, number, default
        self.api, self.git, self.model_key, self.logs = api, git, model_key, logs
        self.root = f'{review.API}/repos/{repo}'
        self.endpoint = f'{self.root}/pulls/{number}'
        self.comment_url = f'{self.root}/issues/{number}/comments'

    def call(self, endpoint, body=None, **kwargs):
        return self.api(endpoint, self.token, body, **kwargs)

    def comments(self):
        result = []
        for page in range(1, 101):
            rows = self.call(f'{self.comment_url}?per_page=100&page={page}')
            result.extend(rows)
            if len(rows) < 100:
                return result
        raise ValueError('comment pagination budget exceeded')

    def status(self, sha, state, reason, comments):
        marker = f'<!-- job-agent-autofix-status:{sha}:{state} -->'
        if not any(c.get('user', {}).get('login') == BOT and c.get('body', '').startswith(marker) for c in comments):
            self.call(self.comment_url, {'body': marker+f'\nAutomatic repair **{state}** for `{sha}`: {reason}\nNo automatic approval, merge or deployment.'})
        review.summary(f'{state}: {reason}')

    def latest_ci(self, sha):
        # PR and explicitly dispatched CI both record the PR head SHA. Match the
        # trusted workflow path as well; a similarly named workflow is not CI.
        data = self.call(f'{self.root}/actions/workflows/ci.yml/runs?head_sha={sha}&per_page=100')
        runs = [run for run in data['workflow_runs'] if run.get('head_sha') == sha
                and run.get('path') == '.github/workflows/ci.yml']
        # Token-created commits can also produce an approval-blocked PR run.
        # Prefer an executed/dispatched alternative, retaining real failures.
        available = [run for run in runs if run.get('conclusion') != 'action_required']
        runs = available or runs
        return max(runs, key=lambda run: run['id']) if runs else None

    def source_context(self, sha, base):
        self.git('-c', 'core.hooksPath=/dev/null', 'fetch', '--no-tags', '--no-recurse-submodules',
                 'origin', f'pull/{self.number}/head', base)
        merge_base = self.git('merge-base', base, sha).decode().strip()
        paths = self.git('diff', '--name-only', '-z', merge_base, sha, '--').decode().strip('\0').split('\0')
        if any(not allowed_path(path) for path in paths):
            raise ValueError('PR touches workflow, dependency, deployment or unsupported paths; owner required')
        if len(paths) > 12:
            raise ValueError('too many changed files for bounded automatic repair')
        diff = review.validate_diff(self.git('-c', 'core.attributesFile=/dev/null', 'diff',
                 '--no-ext-diff', '--no-textconv', '--binary', merge_base, sha, '--'))
        files = {}
        for path in paths:
            entry = self.git('ls-tree', '-z', sha, '--', path).decode()
            if not entry.startswith('100644 blob '):
                raise ValueError('deleted, executable or symlink files require owner handling')
            text = self.git('show', f'{sha}:{path}').decode('utf-8', errors='strict')
            if '\0' in text:
                raise ValueError('binary input is unsupported')
            files[path] = text
        if sum(len(v.encode()) for v in files.values()) > 120000:
            raise ValueError('complete source context exceeds budget')
        return files, diff

    def evidence(self, ci):
        result = []
        data = self.call(f'{self.root}/actions/runs/{ci["id"]}/jobs?per_page=100')
        failed = [job for job in data['jobs'] if job.get('conclusion') == 'failure']
        for job in failed[:2]:
            try:
                log = self.logs(f'{self.root}/actions/jobs/{job["id"]}/logs', self.token)
            except Exception:
                log = 'Log retrieval unavailable; do not infer missing failure details.'
            result.append({'job': job.get('name'), 'steps': job.get('steps', []), 'log_tail': log})
        return result

    def run(self):
        pr = self.call(self.endpoint)
        if (pr.get('state') != 'open' or pr.get('draft')
                or not trusted_author(pr, self.repo)
                or pr.get('head', {}).get('repo', {}).get('full_name') != self.repo
                or pr.get('base', {}).get('ref') != self.default):
            review.summary('SKIPPED: only ready same-repository maintainer PRs to the default branch are eligible.')
            return
        sha, base = pr['head']['sha'], pr['base']['sha']
        if not SHA.fullmatch(sha) or not SHA.fullmatch(base):
            raise ValueError('invalid commit SHA')
        comments = self.comments()
        ledger = read_ledger(comments)
        if any(row['head'] == sha for _, row in ledger):
            review.summary('SKIPPED: this head already has a repair reservation; no automatic retry.')
            return
        if ledger and ledger[-1][1]['state'] != 'pushed':
            self.status(sha, 'stopped', 'An earlier reserved attempt is incomplete; owner recovery required.', comments)
            return
        result = next((read_result(c.get('body', ''), sha, base) for c in reversed(comments)
                       if c.get('user', {}).get('login') == BOT and read_result(c.get('body', ''), sha, base)), None)
        ci = self.latest_ci(sha)
        if not result or not ci or ci['status'] != 'completed':
            review.summary('WAITING: current-head CI and a completed structured review are both required.')
            return
        if ci['conclusion'] not in ('success', 'failure'):
            self.status(sha, 'stopped', 'CI was cancelled, skipped or unavailable; inspect the run.', comments)
            return
        important = [finding for finding in result['findings']
                     if finding.get('category', 'important' if finding['priority'] <= 2 else 'nit') == 'important']
        if ci['conclusion'] == 'success' and not important:
            self.status(sha, 'verified', 'CI passed and review has no important findings. Human review remains required.', comments)
            return
        if len(ledger) >= MAX_ROUNDS:
            self.status(sha, 'stopped', 'The three-round limit is exhausted; reassess root cause, design and findings.', comments)
            return
        if not self.model_key:
            self.status(sha, 'stopped', 'Model credential unavailable; no repair attempted.', comments)
            return
        try:
            files, diff = self.source_context(sha, base)
        except ValueError as error:
            self.status(sha, 'stopped', str(error), comments)
            return
        context = {'head': sha, 'title': pr['title'], 'diff': diff, 'files': files,
                   'findings': important, 'ci': self.evidence(ci) if ci['conclusion'] == 'failure' else []}
        if not review.current(self.call(self.endpoint), sha):
            raise ValueError('head changed before repair reservation')
        value = dict(round=len(ledger)+1, head=sha, state='reserved')
        reservation = self.call(self.comment_url, {'body': ledger_body(value)})
        # Reserve before the only paid call. A crash or unknown result consumes
        # the attempt and blocks automatic retries, even on a later commit.
        request = review.request_body('UNTRUSTED REPAIR CONTEXT:\n'+json.dumps(context, ensure_ascii=True))
        request['instructions'] = INSTRUCTIONS
        request['max_output_tokens'] = 16000
        response = self.api(review.MODEL_API, self.model_key, request)
        changes = validate_changes(review.response_text(response, max_chars=120000), files)
        for change in changes:
            if change['path'] not in files and self.git('ls-tree', '-z', sha, '--', change['path']):
                raise ValueError('new regression test would overwrite an unseen file')
        if not review.current(self.call(self.endpoint), sha):
            raise ValueError('head changed during repair; no commit published')
        if not review.current(self.call(self.endpoint), sha):
            raise ValueError('head changed before publication')
        # Unlike a non-force REST ref update, expectedHeadOid also rejects an
        # owner rewind to an ancestor between the last read and publication.
        mutation = 'mutation CreateRepairCommit($input: CreateCommitOnBranchInput!) { createCommitOnBranch(input: $input) { commit { oid } } }'
        response = self.call(review.API+'/graphql', {'query': mutation, 'variables': {'input': {
            'branch': {'repositoryNameWithOwner': self.repo, 'branchName': pr['head']['ref']},
            'expectedHeadOid': sha,
            'message': {'headline': f'fix: automatic PR repair round {value["round"]}'},
            'fileChanges': {'additions': [{'path': change['path'],
                'contents': base64.b64encode(change['content'].encode('utf-8')).decode()} for change in changes]},
        }}}, method='POST')
        if response.get('errors'):
            raise ValueError('atomic commit publication rejected; inspect head and reservation')
        output = ((response.get('data') or {}).get('createCommitOnBranch') or {}).get('commit') or {}
        output_sha = output.get('oid', '')
        if not SHA.fullmatch(output_sha):
            raise ValueError('atomic commit result unavailable; inspect branch before any retry')
        value.update(state='pushed', output=output_sha)
        self.call(f'{self.root}/issues/comments/{reservation["id"]}', {'body': ledger_body(value)}, method='PATCH')
        # GITHUB_TOKEN pushes do not trigger ordinary push/PR workflows. Explicit
        # dispatch is required, and each workflow must validate its trusted ref.
        self.call(f'{self.root}/actions/workflows/ci.yml/dispatches', {'ref': pr['head']['ref']}, method='POST')
        self.call(f'{self.root}/actions/workflows/model-review.yml/dispatches',
                  {'ref': self.default, 'inputs': {'pr_number': str(self.number)}}, method='POST')
        review.summary(f'Repair round {value["round"]} pushed {output_sha}; CI and review dispatched. Not verified yet.')


def route_ci(event, repo, token):
    run = event['workflow_run']
    if (run.get('path') != '.github/workflows/ci.yml' or run.get('repository', {}).get('full_name') != repo
            or run.get('event') not in ('pull_request', 'workflow_dispatch')):
        return
    root = f'{review.API}/repos/{repo}'
    default = event['repository']['default_branch']
    branch = run.get('head_branch', '')
    # Filter by original branch AND current head; workflow_run PR arrays may be
    # empty for explicitly dispatched CI. Never trust an artifact for PR identity.
    head = urllib.parse.quote(repo.split('/')[0]+':'+branch, safe='')
    prs = review.http_json(f'{root}/pulls?state=open&head={head}&per_page=100', token)
    for pr in prs:
        if pr['head']['sha'] == run.get('head_sha') and pr['head']['repo']['full_name'] == repo:
            review.http_json(f'{root}/actions/workflows/autofix.yml/dispatches', token,
                             {'ref': default, 'inputs': {'pr_number': str(pr['number'])}}, method='POST')


def main():
    repo, token = os.environ['GITHUB_REPOSITORY'], os.environ['GH_TOKEN']
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    default = event['repository']['default_branch']
    if os.environ['GITHUB_EVENT_NAME'] == 'workflow_run':
        route_ci(event, repo, token)
        return
    if os.environ.get('GITHUB_REF') != 'refs/heads/'+default:
        raise ValueError('repair must run from default branch')
    number = event['inputs']['pr_number']
    if not isinstance(number, str) or not re.fullmatch(r'[1-9][0-9]*', number):
        raise ValueError('noncanonical PR number')
    Controller(repo, token, int(number), default, model_key=os.environ.get('OPENAI_API_KEY', '')).run()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        review.summary(f'FAILED: automatic repair stopped ({type(error).__name__}). Inspect the run and reservation; no automatic retry.')
        sys.exit(1)
