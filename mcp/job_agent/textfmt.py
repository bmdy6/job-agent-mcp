"""Monospace tables for push messages. Fenced blocks render as <pre> in Telegram."""
import unicodedata

FENCE = '```'


def width(text):
    """Monospace columns: CJK and other wide characters take two."""
    return sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in str(text))


def pad(text, size, right=False):
    text = str(text)
    gap = ' '*max(size-width(text), 0)
    return gap+text if right else text+gap


def table(header, rows, numeric=()):
    """Rows of cells under a header, inside a fence."""
    sizes = [max(width(r[i]) for r in [header, *rows]) for i in range(len(header))]
    def line(row):
        return ' '.join(pad(v, sizes[i], right=i in numeric) for i, v in enumerate(row)).rstrip()
    return [FENCE, line(header), *[line(r) for r in rows], FENCE]


def kv(pairs):
    """Two-column key/value block; empty values are dropped."""
    rows = [(k, str(v)) for k, v in pairs if v not in (None, '')]
    size = max((width(k) for k, _ in rows), default=0)
    return '\n'.join([FENCE, *[pad(k, size)+'  '+v for k, v in rows], FENCE])


def clip(text, limit):
    """Shorten by display width, keeping table cells on one phone line."""
    text = ' '.join(str(text or '').split())
    if width(text) <= limit:
        return text
    out = ''
    for c in text:
        if width(out+c) > limit-1:
            break
        out += c
    return out+'…'


def split_parts(text, limit=3000):
    """Split on line boundaries in UTF-16 units; a fence cut by the split is closed and reopened."""
    size = lambda s: len(s.encode('utf-16-le'))//2
    parts, current, inside = [], [], False
    for line in text.split('\n'):
        # A single over-long line is hard-cut so no part exceeds the limit.
        while size(line) > limit:
            head = line.encode('utf-16-le')[:limit*2].decode('utf-16-le', errors='ignore')
            line = line[len(head):]
            parts.append('\n'.join(current+[head]) + ('\n'+FENCE if inside else ''))
            current = [FENCE] if inside else []
        if current and size('\n'.join(current+[line])) + (4 if inside else 0) > limit:
            parts.append('\n'.join(current) + ('\n'+FENCE if inside else ''))
            current = [FENCE] if inside else []
        current.append(line)
        if line.strip() == FENCE:
            inside = not inside
    if current:
        parts.append('\n'.join(current))
    return parts
