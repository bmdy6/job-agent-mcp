"""Ephemeral recruiter addressing; never persist the source identity."""
import re


def prefix(text, identity='', settings=None):
    if settings is not None and not settings.enabled:
        return text
    default = settings.default if settings is not None else '您好，'
    priority = settings.title_priority if settings is not None else ['经理', '总监', '主管', '女士', '先生']
    # Require an explicit gender-addressed name; never guess a surname from prose.
    match = re.match(r'^([\u4e00-\u9fff]{1,4})(女士|先生)(?:\s*[·・|]\s*(.{1,30}))?$', identity.strip())
    address = default
    if match:
        name, gender, title = match.groups()
        honorific = next((v for v in priority if v and (v == gender or v in (title or ''))), None)
        if honorific:
            address = name[0] + honorific + '您好，'
    if text.startswith(address):
        return text
    return address + text
