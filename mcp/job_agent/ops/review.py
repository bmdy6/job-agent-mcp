"""Lane-specific review receipts; inert model JSON never grants execution rights."""
import base64
import hashlib
import json
from pathlib import Path
import re

LANES = ('general', 'security', 'cross')


class BlockingFindingsError(RuntimeError):
    """Valid important findings must survive a publication/rendering failure."""


def finding_id(finding):
    value = [finding['path'], finding['line'], finding['title'], finding['detail']]
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def important(finding):
    return finding.get('category', 'important' if finding['priority'] <= 2 else 'nit') == 'important'


def reviewer_for(options, name):
    return next(r for r in options.reviewers if r.name == name)


def policy_id(options, reviewer):
    if isinstance(reviewer, str):
        reviewer = reviewer_for(options, reviewer)
    prompt = Path(options.repo_path).expanduser() / '.github' / (
        'security-review-prompt.md' if reviewer.lane == 'security' else 'review-prompt.md')
    data = dict(config=reviewer.model_dump(mode='json'), prompt=prompt.read_text(),
                contract=(prompt.parent / 'scripts/review_contract.py').read_text())
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def marker(head, base, lane, policy, findings, *, reviewer=None, status='completed'):
    data = dict(version=3, head=head, base=base, lane=lane, reviewer=reviewer or lane,
                policy=policy, findings=findings, status=status)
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
        if data.get('version') != 3 or data.get('lane') not in LANES:
            return None
        if (not isinstance(data.get('reviewer'), str)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', data['reviewer'])
                or data.get('status') not in ('completed', 'skipped')):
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


def latest(comments, login, lane, policy, *, head=None, base=None, reviewer=None):
    result = None
    for comment in comments:
        if not login or comment.get('user', {}).get('login') != login:
            continue
        data = receipt(comment.get('body', ''))
        if (data and data['lane'] == lane and data['reviewer'] == (reviewer or lane) and data['policy'] == policy
                and (head is None or data['head'] == head)
                and (base is None or data['base'] == base)):
            result = data
    return result
