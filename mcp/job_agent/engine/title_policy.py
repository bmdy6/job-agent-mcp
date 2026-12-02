"""Configured title matching only; never inspect recruiter fields or JD text."""
import re
import unicodedata


def title_excluded(title, settings):
    title = str(title or '')
    # Preserve legacy substring semantics, including whitespace in literal rules.
    if any(word.strip() and word.casefold() in title.casefold() for word in settings.title_exclude):
        return True
    normalized = ' '.join(unicodedata.normalize('NFKC', title).split())
    return any(re.search(pattern, normalized, flags=re.IGNORECASE)
               for pattern in settings.title_exclude_patterns)
