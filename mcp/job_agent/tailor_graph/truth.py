"""Explicit UTF-8 truth sources; private contact/credential lines never become facts."""
import hashlib
import re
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
        try:
            if path.stat().st_size > max_chars * 4:
                raise ValueError('truth_input_too_large')
            content = path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            raise ValueError('truth_source_unreadable') from None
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
    if not facts:
        raise ValueError('truth_has_no_safe_facts')
    return facts, fingerprints
