"""Lane-specific review receipts; inert model JSON never grants execution rights."""
import base64
import hashlib
import json
from pathlib import Path
import re

LANES = ('general', 'security', 'cross')


def finding_id(finding):
    value = [finding['path'], finding['line'], finding['title'], finding['detail']]
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def important(finding):
    return finding.get('category', 'important' if finding['priority'] <= 2 else 'nit') == 'important'


def policy_id(options, lane):
    reviewer = options.cross_reviewer if lane == 'cross' else options.reviewer
    prompt = Path(options.repo_path).expanduser() / '.github' / (
        'security-review-prompt.md' if lane == 'security' else 'review-prompt.md')
    data = dict(command=reviewer.command, model=getattr(reviewer, 'model', ''),
                prompt=prompt.read_text(), lane=lane)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def marker(head, base, lane, policy, findings):
    data = dict(version=2, head=head, base=base, lane=lane, policy=policy, findings=findings)
    encoded = base64.b64encode(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()).decode()
    return f'<!-- job-agent-review-result:{encoded} -->'


def receipt(body):
    match = re.match(r'\A<!-- job-agent-review-result:([A-Za-z0-9+/=]{1,100000}) -->', body)
    if not match:
        return None
    try:
        data = json.loads(base64.b64decode(match[1], validate=True))
        if not isinstance(data, dict):
            return None
        if data.get('version') != 2 or data.get('lane') not in LANES:
            return None
        if any(not re.fullmatch('[a-f0-9]{40}', data[k]) for k in ('head', 'base')):
            return None
        if not re.fullmatch('[a-f0-9]{64}', data['policy']):
            return None
        # Same strict finding shape as review_contract, without importing repo code.
        findings = data['findings']
        if not isinstance(findings, list) or len(findings) > 30:
            return None
        for f in findings:
            if (not isinstance(f, dict) or set(f) not in (
                    {'priority', 'path', 'line', 'title', 'detail'},
                    {'priority', 'path', 'line', 'title', 'detail', 'category'})
                    or type(f['priority']) is not int or f['priority'] not in (1, 2, 3)
                    or type(f['line']) is not int or not 1 <= f['line'] <= 1000000
                    or ('category' in f and f['category'] not in ('important', 'nit', 'pre_existing'))
                    or any(not isinstance(f[k], str) or not f[k].strip() or len(f[k]) > limit
                           for k, limit in [('path', 4096), ('title', 200), ('detail', 1600)])):
                return None
        return data
    except (ValueError, KeyError, TypeError):
        return None


def latest(comments, login, lane, policy, *, head=None, base=None):
    result = None
    for comment in comments:
        if not login or comment.get('user', {}).get('login') != login:
            continue
        data = receipt(comment.get('body', ''))
        if (data and data['lane'] == lane and data['policy'] == policy
                and (head is None or data['head'] == head)
                and (base is None or data['base'] == base)):
            result = data
    return result
