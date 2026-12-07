"""Grouped truth extracts and evidence-grounded greeting prose."""
import hashlib
import html
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from job_agent.platforms.salutation import prefix
from job_agent.platforms.greeting import utf16_length
from job_agent.service.settings import atomic_write
from job_agent.service.model_requests import ProviderRejected, ProviderUnknown
from job_agent.tailor_graph.truth import private_text, redact


def render(selection, facts, job, config, *, client=None, feedback=None, previous_artifacts=None):
    errors = []
    if not isinstance(selection, dict) or set(selection) != {'resume_fact_ids', 'greeting_fact_ids'}:
        return {}, ['Only truth fact ID selections are permitted; remove free-form claims']
    by_id = {fact['id']: fact for fact in facts}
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
    # Emit ancestors only when a selected content fact needs them.
    blocks, active = [], []
    for fact in selected['resume_fact_ids']:
        if fact.get('heading_level'):
            continue
        parents = fact.get('headings', [])
        for index, ident in enumerate(parents):
            if active[:index+1] != parents[:index+1]:
                heading = by_id[ident]
                title = re.sub(r'\*\*\s*\*\*', ' · ', heading['text']).replace('**', '')
                title = re.sub(r'\s*[|｜·]\s*|\s*\t\s*', ' · ', title)
                blocks.append((min(heading['heading_level'] + 1, 6), title))
        blocks.append((0, fact['text']))
        active = parents
    if not blocks:
        return {}, ['Select resume content facts, not only headings']
    markdown = '# 定向简历\n\n' + '\n\n'.join(('#' * level + ' ' if level else '') + text for level, text in blocks) + '\n'
    cap = config.engine.platforms.get(job.get('platform'))
    limit = cap.greeting_max_length if cap and cap.greeting_max_length else 200
    salutation = prefix('', job, config.greetings.salutation)
    # An unavailable prose model falls back to short, verbatim evidence in sentences.
    evidence = next((f['text'].rstrip('。！？.!?') for f in selected['greeting_fact_ids']
                     if not f.get('heading_level') and len(f['text']) <= 80
                     and not re.search(r'求职意向|技能|姓名|[：:、；;\n]', f['text'])), '')
    body = '我想应聘贵公司的岗位。' + (f'我的相关经历是：{evidence}。' if evidence else '希望进一步了解岗位要求。') + '希望有机会进一步沟通。'
    if client:
        try:
            draft = client('draft_greeting', {'facts': selected['greeting_fact_ids'], 'job': job,
                           'feedback': feedback or [], 'previous_artifacts': previous_artifacts or {},
                           'salutation': salutation, 'greeting_max_length': limit})
        except (ValueError, RuntimeError, OSError, ProviderRejected, ProviderUnknown):
            draft = None
        if isinstance(draft, dict) and isinstance(draft.get('body'), str) and draft['body'].strip():
            body = draft['body'].strip()
    greeting = prefix(body, job, config.greetings.salutation)
    sentences = re.split(r'[。！？!?]+|\.(?:\s+|$)', greeting[len(salutation):])
    if sentences[-1].strip() or not 3 <= sum(bool(s.strip()) for s in sentences) <= 5:
        errors.append('Greeting must contain 3-5 complete sentences')
    if utf16_length(greeting) > limit:
        errors.append(f'Greeting exceeds UTF-16 limit {limit}; shorten the prose or select fewer facts')
    if not greeting.startswith(prefix('', job, config.greetings.salutation)):
        errors.append('Greeting salutation invalid')
    if private_text(markdown) or private_text(greeting):
        errors.append('Private data is not permitted in artifacts')
    document = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>定向简历</title>'
                '<style>@page { size: A4; margin: 14mm; }'
                'body{max-width:182mm;margin:2rem auto;color:rgb(34,34,34);overflow-wrap:anywhere;'
                'font:10.5pt/1.5 "PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif}'
                'h1{font-size:18pt;margin:0 0 4mm}h2{font-size:14pt;margin:4mm 0 2mm;'
                'border-bottom:1px solid #ddd;padding-bottom:1mm}'
                'h3,h4,h5,h6{font-size:11pt;margin:3mm 0 1.5mm}p{margin:0 0 1.5mm;white-space:pre-line}'
                '@media print{body{margin:0;max-width:none}p{break-inside:avoid;orphans:2;widows:2}'
                'h1,h2,h3,h4,h5,h6{break-after:avoid}}</style>'
                '<h1>定向简历</h1>' + ''.join(f'<h{level}>{html.escape(text)}</h{level}>' if level else '<p>'+html.escape(text)+'</p>'
                                           for level, text in blocks) + '</html>')
    return {'markdown': markdown, 'html': document, 'greeting': greeting}, errors


def _export_pdf(html_path):
    pdf_path = html_path.with_suffix('.pdf')
    if pdf_path.is_symlink():
        raise ValueError('artifact_symlink')
    try:
        # An override is an executable path/name, never a shell command.
        candidates = (os.environ.get('JOB_AGENT_CHROME_BIN') or os.environ.get('CHROME_BIN') or '',
                      'google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser',
                      'microsoft-edge', 'microsoft-edge-stable',
                      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
                      '/Applications/Chromium.app/Contents/MacOS/Chromium',
                      '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge')
        browser = next((found for name in candidates if (found := shutil.which(name))), None)
        if not browser:
            logging.getLogger(__name__).warning('PDF export skipped: Chrome/Chromium/Edge not found')
            return None
        # Isolate the browser profile and output; failed exports cannot reuse a stale PDF.
        with tempfile.TemporaryDirectory(prefix='.pdf-', dir=html_path.parent) as tmp:
            output = Path(tmp)/'target.pdf'
            subprocess.run([browser, '--headless=new', '--disable-gpu', '--no-pdf-header-footer',
                            '--user-data-dir='+str(Path(tmp)/'profile'), '--print-to-pdf='+str(output),
                            html_path.resolve().as_uri()], check=True, timeout=30,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            content = output.read_bytes()
            if not content.startswith(b'%PDF-'):
                raise ValueError('invalid_pdf')
            atomic_write(pdf_path, content)
        return content
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logging.getLogger(__name__).warning('PDF export failed (%s); Markdown/HTML retained', type(exc).__name__)
        return None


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
    pdf = _export_pdf(folder/'target.html')
    if pdf is not None:
        paths['pdf'] = str(folder/'target.pdf')
        hashes['pdf'] = hashlib.sha256(pdf).hexdigest()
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
