"""Check local Markdown file targets without making network requests."""
from pathlib import Path
import re
from urllib.parse import unquote

root = Path(__file__).resolve().parents[2]
errors = []
# Public entry points; historical/internal docs contain legacy references.
files = [root / 'README.md', root / 'README.zh-CN.md', *sorted((root / 'docs/en').glob('*.md')), root / 'docs/ci.md']
for source in files:
    text = re.sub(r'```.*?```', '', source.read_text(), flags=re.S)
    for target in re.findall(r'!?\[[^\]]*\]\(([^\s)]+)(?:\s+"[^"]*")?\)', text):
        target = unquote(target.strip('<>').split('#')[0])
        if not target or re.match(r'[a-zA-Z][a-zA-Z0-9+.-]*:', target) or target.startswith('/'):
            continue
        if not (source.parent / target).exists():
            errors.append(f'{source.relative_to(root)}: missing {target}')
if errors:
    raise SystemExit('\n'.join(errors))
print(f'Checked local file targets in {len(files)} public Markdown documents (anchors and remote URLs excluded).')
