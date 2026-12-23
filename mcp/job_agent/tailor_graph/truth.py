"""Explicit UTF-8 truth sources; private contact/credential lines never become facts."""
import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path
import yaml
from job_agent.config import job_agent_home, reject_test_production_path

PRIVATE = re.compile(r'(?<!\d)\d{11,18}(?!\d)|(?<!\d)(?:\+?86[- ]?)?1[3-9](?:[- ]?\d){9}(?!\d)|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|'
                     r'(?i:api[_ -]?key|token|password|secret|身份证|住址|家庭地址|电话|手机|微信|薪资流水)|'
                     r'-----BEGIN|\bsk-[A-Za-z0-9_-]{16,}|https?://\S+[?]\S+')


def private_text(text):
    return bool(PRIVATE.search(text))


def redact(text):
    return '[已隐藏私人信息]' if private_text(str(text)) else str(text)


def resolve_path(raw):
    if not raw or not raw.strip():
        raise ValueError('truth_path_missing')
    path = Path(raw.replace('$JOB_AGENT_HOME', str(job_agent_home()))).expanduser().resolve()
    reject_test_production_path(path)
    return path


def read_document(path, max_chars):
    try:
        if path.stat().st_size > max_chars * 4:
            raise ValueError('truth_input_too_large')
        content = path.read_bytes().decode('utf-8')
    except (OSError, UnicodeError):
        raise ValueError('truth_source_unreadable') from None
    if len(content) > max_chars:
        raise ValueError('truth_input_too_large')
    return content


def resume_template(sources, max_chars):
    if sources.resume_template_html:
        path = resolve_path(sources.resume_template_html)
        if path.exists():
            if path.suffix.lower() not in {'.html', '.htm'}:
                raise ValueError('resume_template_requires_html')
            return read_document(path, max_chars)
    return ''


def load_truth_blocks(sources, max_chars):
    if not getattr(sources, 'truth_blocks_path', ''):
        return None, ''
    path = resolve_path(sources.truth_blocks_path)
    if path.name.startswith('.') or path.suffix.lower() not in {'.yaml', '.yml'}:
        raise ValueError('truth_blocks_requires_yaml')
    raw = read_document(path, max_chars)
    try:
        loaded = yaml.safe_load(raw)
    except yaml.YAMLError:
        raise ValueError('truth_blocks_yaml_invalid') from None
    from job_agent.domain.resume_blocks import TruthBlocksDocument
    return TruthBlocksDocument.model_validate(loaded), hashlib.sha256(raw.encode()).hexdigest()


class HTMLBlocks(HTMLParser):
    """Locate original element spans without ever serializing or normalizing HTML."""
    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.offsets = [0] + [m.end() for m in re.finditer('\n', source)]
        self.nodes, self.stack = [], []
        self.feed(source)

    def position(self):
        line, column = self.getpos()
        return self.offsets[line-1] + column

    def handle_starttag(self, tag, attrs):
        node = {'tag': tag, 'cls': ' '.join(dict(attrs).get('class', '').split()),
                'start': self.position(), 'end': None,
                'parent': self.stack[-1] if self.stack else None, 'depth': len(self.stack),
                'fixed': tag in {'header', 'footer', 'nav'} or bool(self.stack and self.nodes[self.stack[-1]]['fixed'])}
        self.nodes.append(node)
        if tag not in {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}:
            self.stack.append(len(self.nodes)-1)
        else:
            node['end'] = self.position() + len(self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.nodes[-1]['end'] = self.position() + len(self.get_starttag_text())
        if self.stack and self.stack[-1] == len(self.nodes)-1:
            self.stack.pop()

    def handle_endtag(self, tag):
        for index in range(len(self.stack)-1, -1, -1):
            node = self.nodes[self.stack[index]]
            if node['tag'] == tag:
                node['end'] = self.source.index('>', self.position()) + 1
                self.stack[index:] = []
                break


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if not private_text(str(key)):
                yield from _strings(item)


def load_truth(settings, max_chars):
    sources = settings.truth_sources
    paths = [sources.master_resume_path, *sources.knowledge_profile_paths]
    if sources.greeting_facts_path:
        paths.append(sources.greeting_facts_path)
    facts = []
    fingerprints = []
    total = 0
    for index, raw in enumerate(paths):
        path = resolve_path(raw)
        if path.name.startswith('.') or path.suffix.lower() not in {'.md', '.txt', '.yaml', '.yml'}:
            raise ValueError('truth_requires_explicit_utf8_document')
        content = read_document(path, max_chars)
        total += len(content)
        if total > max_chars:
            raise ValueError('truth_input_too_large')
        fingerprints.append(hashlib.sha256(content.encode()).hexdigest())
        try:
            texts = list(_strings(yaml.safe_load(content))) if path.suffix in {'.yaml', '.yml'} else [content]
        except yaml.YAMLError:
            raise ValueError('truth_yaml_invalid') from None
        source_count = 0
        for text in texts:
            headings = []
            for line in text.splitlines():
                heading = re.match(r'^\s*(#{1,6})\s+', line)
                line = re.sub(r'^\s*(?:#{1,6}\s+|[-*+]\s+)', '', line).strip()
                if not line or private_text(line) or line.startswith(('```', '<', '![')):
                    continue
                source_count += 1
                ident = hashlib.sha256(f'{index}:{line}'.encode()).hexdigest()[:20]
                level = len(heading[1]) if heading else 0
                if level:
                    while headings and headings[-1][0] >= level:
                        headings.pop()
                if not any(f['id'] == ident for f in facts):
                    facts.append({'id': ident, 'text': line, 'source': f'source_{index+1}',
                                  'heading_level': level, 'headings': [ident for _, ident in headings]})
                if level:
                    headings.append((level, ident))
        if index == 0 and not source_count:
            raise ValueError('master_resume_has_no_safe_facts')
    template = resume_template(sources, max_chars)
    if template:
        fingerprints.append(hashlib.sha256(template.encode()).hexdigest())
    blocks_doc, blocks_hash = load_truth_blocks(sources, max_chars)
    if blocks_hash:
        fingerprints.append(blocks_hash)
    if not facts:
        raise ValueError('truth_has_no_safe_facts')
    return facts, fingerprints
