"""Validated machine-readable results; model prose is never an automation command."""
import base64
import json
import re


def trusted_author(pr, repo):
    if pr.get('author_association') in ('OWNER', 'MEMBER', 'COLLABORATOR'):
        return True
    user = pr.get('user') or {}
    return (user.get('type') == 'Bot'
            and user.get('login') in ('linear[bot]', 'linear-code[bot]')
            and (pr.get('head', {}).get('repo') or {}).get('full_name') == repo)


def parse_findings(text, changed_paths):
    value = json.loads(text)
    if not isinstance(value, dict) or set(value) not in ({'findings'}, {'findings', 'resolved'}):
        raise ValueError('expected findings object')
    resolved = value.get('resolved', [])
    if (not isinstance(resolved, list) or len(resolved) > 30
            or any(not isinstance(key, str) or not re.fullmatch('[a-f0-9]{64}', key) for key in resolved)
            or len(set(resolved)) != len(resolved)):
        raise ValueError('invalid resolved finding IDs')
    findings = value['findings']
    if not isinstance(findings, list) or len(findings) > 30:
        raise ValueError('invalid findings list')
    for item in findings:
        if not isinstance(item, dict) or set(item) not in ({'priority', 'path', 'line', 'title', 'detail'}, {'priority', 'path', 'line', 'title', 'detail', 'category'}):
            raise ValueError('invalid finding fields')
        if 'category' in item and item['category'] not in ('important', 'nit', 'pre_existing'):
            raise ValueError('invalid category')
        if type(item['priority']) is not int or item['priority'] not in (1, 2, 3):
            raise ValueError('invalid priority')
        if type(item['line']) is not int or not 1 <= item['line'] <= 1000000:
            raise ValueError('invalid line')
        if not isinstance(item['path'], str) or item['path'] not in changed_paths:
            raise ValueError('finding outside changed paths')
        for key, limit in [('title', 200), ('detail', 1600)]:
            if not isinstance(item[key], str) or not item[key].strip() or len(item[key]) > limit:
                raise ValueError('invalid finding text')
    return findings


def result_marker(sha, base, findings):
    data = dict(version=1, head=sha, base=base, findings=findings)
    encoded = base64.b64encode(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()).decode()
    return f'<!-- job-agent-review-result:{encoded} -->'


def read_result(body, sha, base):
    match = re.match(r'\A<!-- job-agent-review-result:([A-Za-z0-9+/=]+) -->\n?', body)
    if not match or len(match[1]) > 100000:
        return None
    try:
        value = json.loads(base64.b64decode(match[1], validate=True))
        if not isinstance(value, dict):
            return None
        if value.get('version') != 1 or value.get('head') != sha or value.get('base') != base:
            return None
        # Shape validation is repeated even for trusted-bot storage.
        paths = {f['path'] for f in value['findings']}
        parse_findings(json.dumps({'findings': value['findings']}), paths)
        return value
    except (ValueError, TypeError, KeyError):
        return None
