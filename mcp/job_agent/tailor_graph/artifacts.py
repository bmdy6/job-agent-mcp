"""Original resume templates with local permutations and grounded greeting prose."""
import hashlib
import html
import io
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
from job_agent.tailor_graph.truth import (
    private_text, redact, resolve_path, read_document, resume_template, load_truth_blocks, HTMLBlocks
)


RECRUITER_VOICE = ('注意到您在', '看到您在', '期待您能', '期待您加入', '期待您的加入', '欢迎您加入',
                   '欢迎加入', '加入我们', '带入我们', '您的简历', '您的背景', '邀请您')
EXPERIENCE = re.compile(r'项目|经历|经验|projects?|experience', re.I)


def recruiter_voice(text):
    return any(phrase in re.sub(r'\s+', '', text) for phrase in RECRUITER_VOICE)


def _rank(text, jd):
    # Stable ties preserve source order; Chinese bigrams also work without a tokenizer.
    terms = set(re.findall(r'[a-z][a-z0-9+#.-]+|[\u4e00-\u9fff]{2}', jd.casefold()))
    return -sum(term in text.casefold() for term in terms)


def _reorder(source, spans, jd):
    blocks = [source[start:end] for start, end in spans]
    ordered = sorted(blocks, key=lambda text: _rank(html.unescape(re.sub(r'<[^>]*>', '', text)), jd))
    for (start, end), block in reversed(list(zip(spans, ordered))):
        source = source[:start] + block + source[end:]
    return source


def reorder_markdown(source, jd):
    headings = list(re.finditer(r'^(#{1,6})[ \t]+([^\r\n]+).*?(?:\r?\n|$)', source, re.M))
    for index in range(len(headings)-1, -1, -1):
        heading = headings[index]
        if not EXPERIENCE.search(heading[2]) or re.search(r'教育|education', heading[2], re.I):
            continue
        level = len(heading[1])
        end = next((h.start() for h in headings[index+1:] if len(h[1]) <= level), len(source))
        children = [h for h in headings[index+1:] if h.start() < end and len(h[1]) == level+1]
        starts = [h.start() for h in children]
        if not starts:
            starts = [heading.end()+m.start() for m in re.finditer(r'^(?:[-*+] |\d+\. )', source[heading.end():end], re.M)]
        spans = list(zip(starts, starts[1:]+[end]))
        source = _reorder(source, spans, jd)
    return source


def reorder_html(source, jd):
    nodes = HTMLBlocks(source).nodes
    headings = [n for n in nodes if n['end'] and re.fullmatch(r'h[1-6]', n['tag'])]
    sections = [n for n in headings if n['tag'] in {'h1', 'h2'} or
                re.fullmatch(r'项目(?:经历|经验)?|工作(?:经历|经验)?|教育(?:背景|经历)?|技能|projects?|experience|education|skills',
                             re.sub(r'<[^>]*>', '', source[n['start']:n['end']]).strip(), re.I)]
    labels = {n['start']: bool(EXPERIENCE.search(source[n['start']:n['end']]))
              and not re.search(r'教育|education', source[n['start']:n['end']], re.I) for n in sections}
    for section in sections:
        parent = section['parent']
        while parent is not None and nodes[parent]['tag'] not in {'section', 'article', 'body'}:
            parent = nodes[parent]['parent']
        section['scope_end'] = nodes[parent]['end'] if parent is not None else len(source)
    groups = {}
    for node in nodes:
        groups.setdefault(node['parent'], []).append(node)
    # Inner permutations retain their total length, so all original offsets remain valid.
    for children in sorted(groups.values(), key=lambda group: -group[0]['depth']):
        run = []
        for node in children + [None]:
            section = next((h for h in reversed(sections) if node and h['end'] <= node['start']), None)
            eligible = (node and node['end'] and not node['fixed'] and node['tag'] in {'li', 'div', 'article', 'section'}
                        and not re.search(r'\b(?:job|company|role|lead|sub|meta|head|n|r)\b', node['cls'], re.I)
                        and section and labels[section['start']]
                        and section['scope_end'] and node['end'] <= section['scope_end']
                        and not any(node['start'] < h['start'] < node['end'] for h in sections))
            gap = source[run[-1]['end']:node['start']] if run and node else ''
            if run and (not eligible or (node['tag'], node['cls']) != (run[-1]['tag'], run[-1]['cls'])
                        or re.sub(r'<!--.*?-->', '', gap, flags=re.S).strip()):
                source = _reorder(source, [(n['start'], n['end']) for n in run], jd)
                run = []
            if eligible:
                run.append(node)
    return source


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
    sources = config.tailor.truth_sources
    markdown = reorder_markdown(read_document(resolve_path(sources.master_resume_path),
                                               config.scoring.max_input_chars), job.get('jd') or '')
    template = resume_template(sources, config.scoring.max_input_chars)
    cap = config.engine.platforms.get(job.get('platform'))
    limit = cap.greeting_max_length if cap and cap.greeting_max_length else 200
    salutation = prefix('', job, config.greetings.salutation)
    # An unavailable prose model falls back to short, verbatim evidence in sentences.
    evidence = next((f['text'].rstrip('。！？.!?') for f in selected['greeting_fact_ids']
                     if not f.get('heading_level') and len(f['text']) <= 80
                     and not re.search(r'求职意向|技能|姓名|[：:、；;\n]', f['text'])
                     and not recruiter_voice(f['text'])), '')
    body = '我想应聘这个岗位。' + (f'我之前做过：{evidence}。' if evidence else '想进一步了解岗位方向。') + '方便的话可以聊聊。'
    if client:
        try:
            draft = client('draft_greeting', {'facts': selected['greeting_fact_ids'], 'job': job,
                           'feedback': feedback or [], 'previous_artifacts': {'greeting': (previous_artifacts or {}).get('greeting', '')},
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
    if private_text(greeting):
        errors.append('Private data is not permitted in artifacts')
    blocks_doc, _ = load_truth_blocks(sources, config.scoring.max_input_chars)
    if blocks_doc is not None:
        from job_agent.domain.resume_blocks import compose_resume, extract_avatar_data_uri
        preset_name = 'general' if 'general' in blocks_doc.presets else next(iter(blocks_doc.presets))
        composed = compose_resume(
            blocks_doc,
            preset=preset_name,
            jd=job.get('jd') or '',
            city=job.get('city') or '',
            avatar_uri=extract_avatar_data_uri(template),
        )
        return {
            'markdown': composed.markdown,
            'html': composed.html,
            'greeting': greeting,
            'composed': {
                'preset': composed.preset,
                'selected_skills': list(composed.selected_skills),
                'selected_block_ids': list(composed.selected_block_ids),
            },
        }, errors
    document = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>定向简历</title>'
                '<style>@page { size: A4; margin: 14mm; }'
                'body{max-width:182mm;margin:2rem auto;color:rgb(34,34,34);overflow-wrap:anywhere;'
                'font:10.5pt/1.5 "PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif}'
                'h1{font-size:18pt;margin:0 0 4mm}h2{font-size:14pt;margin:4mm 0 2mm;'
                'border-bottom:1px solid #ddd;padding-bottom:1mm}'
                'h3,h4,h5,h6{font-size:11pt;margin:3mm 0 1.5mm}p{margin:0 0 1.5mm;white-space:pre-line}'
                '@media print{body{margin:0;max-width:none}p{break-inside:avoid;orphans:2;widows:2}'
                'h1,h2,h3,h4,h5,h6{break-after:avoid}}</style>'
                + ''.join(f'<h{len(m[1])}>{html.escape(m[2])}</h{len(m[1])}>'
                        if (m := re.match(r'^(#{1,6})\s+(.*)', line)) else '<p>'+html.escape(line)+'</p>'
                        for line in markdown.splitlines() if line.strip()) + '</html>')
    if template:
        document = reorder_html(template, job.get('jd') or '')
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


def count_pdf_pages(pdf_bytes: bytes) -> int:
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes.startswith(b'%PDF-'):
        raise ValueError('invalid_pdf')
    from pypdf import PdfReader
    try:
        return len(PdfReader(io.BytesIO(pdf_bytes)).pages)
    except Exception as exc:
        raise ValueError('invalid_pdf') from exc


def _render_preview_png(pdf_path: Path, png_path: Path) -> bytes | None:
    if png_path.is_symlink():
        raise ValueError('artifact_symlink')
    pdftoppm = shutil.which(os.environ.get('JOB_AGENT_PDFTOPPM_BIN') or 'pdftoppm')
    if not pdftoppm:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix='.png-', dir=pdf_path.parent) as tmp:
            prefix_path = Path(tmp) / 'page'
            subprocess.run(
                [pdftoppm, '-png', '-r', '180', '-f', '1', '-l', '1', str(pdf_path), str(prefix_path)],
                check=True, timeout=30, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            rendered = sorted(Path(tmp).glob('page-*.png'))
            if not rendered:
                return None
            content = rendered[0].read_bytes()
            if not content.startswith(b'\x89PNG\r\n\x1a\n'):
                raise ValueError('invalid_png')
            atomic_write(png_path, content)
            return content
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logging.getLogger(__name__).warning('Preview PNG export failed (%s); PDF retained', type(exc).__name__)
        return None


def export_pdf_and_preview(html_path: Path, *, export_preview: bool = True, single_page_required: bool = False):
    """Shared HTML -> PDF -> page-count -> PNG preview pipeline."""
    pdf_bytes = _export_pdf(html_path)
    if pdf_bytes is None:
        return None, None, None
    pages = None
    try:
        pages = count_pdf_pages(pdf_bytes)
    except ValueError:
        if single_page_required:
            raise
    if single_page_required and pages != 1:
        raise ValueError(f'pdf_exceeds_single_page:{pages}')
    png_bytes = None
    if export_preview:
        png_path = html_path.parent / (html_path.stem + '-preview.png')
        png_bytes = _render_preview_png(html_path.with_suffix('.pdf'), png_path)
    return pdf_bytes, pages, png_bytes


def write_artifacts(root, ident, rendered, *, single_page_required: bool = False, export_preview_png: bool = True):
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
    pdf, _pages, png = export_pdf_and_preview(
        folder/'target.html',
        export_preview=export_preview_png,
        single_page_required=single_page_required,
    )
    if pdf is not None:
        paths['pdf'] = str(folder/'target.pdf')
        hashes['pdf'] = hashlib.sha256(pdf).hexdigest()
    if png is not None:
        paths['preview_png'] = str(folder/'target-preview.png')
        hashes['preview_png'] = hashlib.sha256(png).hexdigest()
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
            'resume_changes': '保留完整原版简历，仅按 JD 局部重排项目/经历条目；未添加事实',
            'greeting': state['rendered']['greeting'], 'artifacts': paths}
