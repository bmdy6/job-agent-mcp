"""Advisory review runner. Execute only this script from a trusted base commit.

No PR code is checked out, imported, installed, or run. No automatic API retries.
"""
import html
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_contract import parse_findings, result_marker, trusted_author

MAX_DIFF_BYTES = 120_000
MAX_RESPONSE_BYTES = 1_000_000
API = 'https://api.github.com'
MODEL_API = 'https://api.openai.com/v1/responses'
INSTRUCTIONS = (Path(__file__).resolve().parents[1] / 'review-prompt.md').read_text()


def request_body(diff):
    return {'model': 'gpt-6.1-sol', 'service_tier': 'priority', 'store': False,
            'instructions': INSTRUCTIONS, 'input': 'UNTRUSTED GIT DIFF:\n' + diff,
            'max_output_tokens': 6000}


def validate_diff(diff):
    if len(diff) > MAX_DIFF_BYTES:
        raise ValueError('complete diff exceeds 120000 bytes; no partial model review was requested')
    if (re.search(br'(?m)^GIT binary patch\r?$', diff)
            or re.search(br'(?m)^Binary files .+ differ\r?$', diff)):
        raise ValueError('binary changes require human review; no complete text review possible')
    return diff.decode('utf-8', errors='strict')


def response_text(response, max_chars=30000):
    if response.get('status') != 'completed':
        raise ValueError('model response was not completed; review unavailable')
    text = '\n'.join(part['text'] for item in response.get('output', [])
                     if item.get('type') == 'message' for part in item.get('content', [])
                     if part.get('type') == 'output_text')
    if not text.strip() or len(text) > max_chars:
        raise ValueError('empty or oversized model output; review unavailable')
    return text


def safe_comment(text):
    # Keep output inert as Markdown text: no mentions, links, HTML or image embeds.
    text = html.escape(text, quote=False).replace('@', '@\u200b').replace('://', ':\u200b//')
    return re.sub(r'([\\`*_{}\[\]()!|])', r'\\\1', text)


class ReviewOutputTooLarge(ValueError):
    pass


def format_comment(sha, base, findings):
    rendered = '\n\n'.join(f'P{f["priority"]} {f["path"]}:{f["line"]} — {f["title"]}\n{f["detail"]}'
                           for f in findings) or 'No actionable findings in the supplied diff. This is not approval.'
    marker = f'<!-- job-agent-model-review:{sha} -->'
    body = (result_marker(sha, base, findings) + '\n' + marker + f'\n### Advisory model review\n\nHead: `{sha}` · model: `gpt-6.1-sol` · requested tier: `priority`\n\n'
            + safe_comment(rendered) + '\n\nReview covers the complete text diff only; no tests or full repository context. Human review is required.')
    # Include encoding and escaping overhead. A byte ceiling is stricter than
    # GitHub's character ceiling and avoids accepting valid-but-unpublishable JSON.
    if len(body.encode('utf-8')) > 60000:
        raise ReviewOutputTooLarge('complete review comment exceeds publication budget')
    return body


def current(pr, sha):
    return pr.get('state') == 'open' and pr['head']['sha'] == sha


def http_json(url, token, body=None, limit=MAX_RESPONSE_BYTES, method=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': 'Bearer ' + token,
        'Accept': 'application/vnd.github+json' if url.startswith(API + '/') else 'application/json',
        'Content-Type': 'application/json', 'User-Agent': 'job-agent-model-review'})
    with urllib.request.urlopen(request, timeout=120) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('API response exceeds safety limit')
    return json.loads(raw) if raw else {}


def summary(message):
    print(message)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
            output.write(message + '\n')


def git(*args):
    return subprocess.check_output(['git', *args], timeout=60)


def main():
    repo = os.environ['GITHUB_REPOSITORY']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError('invalid repository')
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    manual = os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch'
    raw_number = event['inputs']['pr_number'] if manual else str(event['number'])
    # Match workflow concurrency's raw input exactly: aliases must never enter a
    # different concurrency group and charge the same PR concurrently.
    if not isinstance(raw_number, str) or not re.fullmatch(r'[1-9][0-9]*', raw_number):
        raise ValueError('PR number must be a canonical positive integer')
    number = int(raw_number)
    if str(number) != raw_number:
        raise ValueError('noncanonical PR number')
    if manual and os.environ.get('GITHUB_REF') != 'refs/heads/' + event['repository']['default_branch']:
        raise ValueError('manual review must run from the default branch')
    github_key = os.environ['GH_TOKEN']
    endpoint = f'{API}/repos/{repo}/pulls/{number}'
    pr = http_json(endpoint, github_key)
    if pr['state'] != 'open' or pr.get('draft'):
        summary('SKIPPED: PR is closed or draft; no model call.')
        return
    if not manual and not trusted_author(pr, repo):
        summary('SKIPPED: external author requires maintainer workflow_dispatch; no model call.')
        return
    sha, base = pr['head']['sha'], pr['base']['sha']
    if not all(re.fullmatch('[0-9a-f]{40}', value) for value in (sha, base)):
        raise ValueError('invalid commit SHA')
    marker = f'<!-- job-agent-model-review:{sha} -->'
    comments_url = f'{API}/repos/{repo}/issues/{number}/comments'
    # Paginate instead of silently missing earlier reviews. Cap -> fail visibly.
    for page in range(1, 101):
        comments = http_json(f'{comments_url}?per_page=100&page={page}', github_key)
        if any(c.get('user', {}).get('login') == 'github-actions[bot]' and marker in c.get('body', '') for c in comments):
            summary(f'SKIPPED: head {sha} already reviewed; no repeated model charge.')
            return
        if len(comments) < 100:
            break
    else:
        raise ValueError('comment pagination safety limit reached')
    if not os.environ.get('OPENAI_API_KEY'):
        summary('SKIPPED: OPENAI_API_KEY is missing. Model review did not run; this is not approval.')
        return
    # Fetch objects only. Never checkout a head, invoke hooks, filters or PR scripts.
    git('-c', 'core.hooksPath=/dev/null', 'fetch', '--no-tags', '--no-recurse-submodules',
        'origin', f'pull/{number}/head', base)
    # Verify that the expected head object exists even if FETCH_HEAD is the base.
    git('cat-file', '-e', sha + '^{commit}')
    merge_base = git('merge-base', base, sha).decode().strip()
    raw = git('-c', 'core.attributesFile=/dev/null', 'diff', '--no-ext-diff', '--no-textconv',
              '--no-renames', '--binary', merge_base, sha, '--')
    try:
        diff = validate_diff(raw)
    except (ValueError, UnicodeError) as error:
        summary('SKIPPED: ' + str(error) + '. Human review required; no model call.')
        return
    if not diff.strip():
        summary('SKIPPED: empty diff; no model call.')
        return
    if not current(http_json(endpoint, github_key), sha):
        summary('SKIPPED: PR head changed before model call.')
        return
    # Persist a charge reservation BEFORE the single model call. Failures/reruns do
    # not charge this head again; a maintainer must deliberately remove it to retry.
    reservation = http_json(comments_url, github_key, {'body': marker + f'\nModel review reserved for `{sha}`. A missing completed result means review is unavailable; check the workflow run. This is not approval.'})
    response = http_json(MODEL_API, os.environ['OPENAI_API_KEY'], request_body(diff))
    text = response_text(response)
    changed_paths = set(git('diff', '--name-only', '-z', merge_base, sha, '--').decode().split('\0'))
    findings = parse_findings(text, changed_paths)
    if not current(http_json(endpoint, github_key), sha):
        raise ValueError('PR changed during model review; stale result was not published')
    try:
        body = format_comment(sha, base, findings)
    except ReviewOutputTooLarge:
        http_json(f"{API}/repos/{repo}/issues/comments/{int(reservation['id'])}", github_key,
                  {'body': marker+f'\nReview unavailable for `{sha}`: the complete encoded result exceeds the comment budget. No findings were truncated or accepted; owner review is required. The paid reservation remains in place.'}, method='PATCH')
        raise
    http_json(f"{API}/repos/{repo}/issues/comments/{int(reservation['id'])}", github_key, {'body': body}, method='PATCH')
    summary(f'Published advisory review for head {sha}; no merge or code modification performed.')
    if os.environ.get('AUTOFIX_WORKFLOW') == 'autofix.yml':
        default = event['repository']['default_branch']
        http_json(f'{API}/repos/{repo}/actions/workflows/autofix.yml/dispatches', github_key,
                  {'ref': default, 'inputs': {'pr_number': str(number)}}, method='POST')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # Never print API error bodies, request payloads, credentials or diff contents.
        summary(f'FAILED: model review unavailable ({type(error).__name__}). Check trusted workflow configuration; no automatic retry.')
        sys.exit(1)
