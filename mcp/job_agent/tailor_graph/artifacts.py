"""Extractive artifacts: model-selected IDs are the only candidate claims allowed."""
import hashlib
import html
from pathlib import Path
from job_agent.platforms.salutation import prefix
from job_agent.platforms.greeting import utf16_length
from job_agent.service.settings import atomic_write
from job_agent.tailor_graph.truth import private_text, redact


def render(selection, facts, job, config):
    errors = []
    if not isinstance(selection, dict) or set(selection) != {'resume_fact_ids', 'greeting_fact_ids'}:
        return {}, ['Only truth fact ID selections are permitted; remove free-form claims']
    by_id = {fact['id']: fact['text'] for fact in facts}
    selected = {}
    for key in ('resume_fact_ids', 'greeting_fact_ids'):
        ids = selection.get(key)
        if (not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in by_id for i in ids)
                or len(set(ids)) != len(ids)):
            errors.append('Select nonempty unique IDs present in the truth sources: '+key)
        else:
            selected[key] = [by_id[i] for i in ids]
    if errors:
        return {}, errors
    # The JD and model analysis never become candidate assertions.
    markdown = '# 定向简历\n\n' + '\n\n'.join(selected['resume_fact_ids']) + '\n'
    body = ''.join(selected['greeting_fact_ids'])
    greeting = prefix(body, job, config.greetings.salutation)
    cap = config.engine.platforms.get(job.get('platform'))
    limit = cap.greeting_max_length if cap and cap.greeting_max_length else 200
    if utf16_length(greeting) > limit:
        errors.append(f'Greeting exceeds UTF-16 limit {limit}; select fewer facts')
    if not greeting.startswith(prefix('', job, config.greetings.salutation)):
        errors.append('Greeting salutation invalid')
    if private_text(markdown) or private_text(greeting):
        errors.append('Private data is not permitted in artifacts')
    document = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>定向简历</title>'
                '<style>body{max-width:48rem;margin:3rem auto;font:16px/1.7 sans-serif}'
                '@media print{body{margin:0;max-width:none}p{break-inside:avoid}}</style>'
                '<h1>定向简历</h1>' + ''.join('<p>'+html.escape(text)+'</p>' for text in selected['resume_fact_ids']) + '</html>')
    return {'markdown': markdown, 'html': document, 'greeting': greeting}, errors


def write_artifacts(root, ident, rendered):
    folder = Path(root)/ident
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink():
        raise ValueError('artifact_directory_symlink')
    paths, hashes = {}, {}
    for kind, name in (('markdown', 'target.md'), ('html', 'target.html')):
        path = folder/name
        if path.is_symlink():
            raise ValueError('artifact_symlink')
        content = rendered[kind].encode()
        atomic_write(path, content)
        paths[kind] = str(path)
        hashes[kind] = hashlib.sha256(content).hexdigest()
    return paths, hashes


def verify_artifacts(state):
    for kind, raw in state['preview']['artifacts'].items():
        path = Path(raw)
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != state['artifact_hashes'][kind]:
            raise ValueError('artifact_changed_requires_new_review')


def preview(state, paths):
    return {'match_points': state['tiering']['match_points'],
            'matched_facts': len(state['analysis'].get('matches', [])),
            'gaps': [redact(v) for v in state['analysis'].get('gaps', [])],
            'resume_changes': '仅选择并重排已核验事实；未添加新经历、技能或指标',
            'greeting': state['rendered']['greeting'], 'artifacts': paths}
