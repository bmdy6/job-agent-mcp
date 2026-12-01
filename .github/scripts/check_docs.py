"""Check public Markdown file targets and GitHub-style local heading anchors."""
from pathlib import Path
import re
from urllib.parse import unquote


def anchors(text):
    text = re.sub(r'```.*?```', '', text, flags=re.S)
    found, counts = set(), {}
    for heading in re.findall(r'^ {0,3}#{1,6}\s+(.+?)\s*#*$', text, re.M):
        heading = re.sub(r'!?\[([^\]]+)\]\([^)]*\)', r'\1', heading)
        heading = re.sub(r'<[^>]+>', '', heading).lower()
        slug = re.sub(r'[^\w\- ]', '', heading).replace(' ', '-')
        index = counts.get(slug, 0)
        counts[slug] = index + 1
        found.add(slug + (f'-{index}' if index else ''))
    found.update(re.findall(r'<(?:a|h[1-6])\s+[^>]*(?:id|name)=["\x27]([^"\x27]+)', text))
    return found


def check(root, files):
    errors = []
    for source in files:
        text = re.sub(r'```.*?```', '', source.read_text(), flags=re.S)
        for target in re.findall(r'!?\[[^\]]*\]\(([^\s)]+)(?:\s+"[^"]*")?\)', text):
            target = unquote(target.strip('<>'))
            if re.match(r'[a-zA-Z][a-zA-Z0-9+.-]*:', target) or target.startswith('/'):
                continue
            path, _, fragment = target.partition('#')
            destination = source.parent / path if path else source
            if not destination.is_file():
                # Directory links remain valid navigation targets.
                if not destination.is_dir():
                    errors.append(f'{source.relative_to(root)}: missing {target}')
            elif fragment and destination.suffix == '.md' and fragment not in anchors(destination.read_text()):
                errors.append(f'{source.relative_to(root)}: missing anchor {target}')
    return errors


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[2]
    files = [root/'README.md', root/'README.zh-CN.md',
             *sorted((root/'docs/en').glob('*.md')), root/'docs/ci.md',
             root/'docs/quickstart.md', root/'docs/local-init.md', root/'mcp/README.md']
    errors = check(root, files)
    if errors:
        raise SystemExit('\n'.join(errors))
    print(f'Checked local targets and heading anchors in {len(files)} public documents.')
