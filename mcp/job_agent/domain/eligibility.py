"""Pure rules shared by collection and daily delivery."""
from collections.abc import Mapping, Sequence
import re


def is_part_time_salary(salary: str) -> bool:
    text = salary.replace(' ', '')
    return any(word in text for word in ('/天', '/时', '/小时', '每天', '每小时', '日薪', '时薪'))


def parse_monthly_salary_lower_k(salary: str) -> float | None:
    """Monthly K, monthly 万, annual 万 and yuan; unknown/negotiable passes."""
    text = salary.replace(',', '').strip().lower()
    if '面议' in text or is_part_time_salary(text):
        return None
    match = re.search(r'(\d+(?:\.\d+)?)\s*(?:[-~～—至]\s*\d+(?:\.\d+)?)?\s*(k|千|万|元)', text)
    if not match:
        return None
    value = float(match[1]) * {'k': 1, '千': 1, '万': 10, '元': .001}[match[2]]
    if '/年' in text or '年薪' in text:
        value /= 12
    return value


def _contains(text, patterns):
    return any(word.strip() and word.casefold() in text.casefold() for word in patterns or ())


def _role_pattern(text, pattern):
    # Allow spaces between role terms, but avoid matching RAG inside Storage.
    pattern = pattern.strip().casefold()
    if not pattern:
        return False
    parts = re.findall(r'[a-z0-9]+|[^\s]', pattern)
    regex = r'\s*'.join(map(re.escape, parts))
    if pattern[0].isascii() and pattern[0].isalnum():
        regex = r'(?<![a-z0-9])' + regex
    if pattern[-1].isascii() and pattern[-1].isalnum():
        regex += r'(?![a-z0-9])'
    return bool(re.search(regex, text.casefold()))


def matches_target_role(title: str, jd: str = '', include_keywords=()) -> bool:
    """Only configured title rules pass; Python backend may use AI evidence in JD."""
    if not include_keywords:
        return True
    if any(_role_pattern(title, word) for word in include_keywords):
        return True
    if not any(_role_pattern(title, word) for word in ('Python后端', 'Python开发')):
        return False
    # A Python role can match the AI context of an enabled positive rule,
    # but incidental non-AI keywords in its JD cannot qualify it.
    markers = ('AI', '大模型', 'Agent', 'LLM', '智能体', 'AIGC', 'RAG', 'Prompt')
    return any(_role_pattern(rule, marker) and _role_pattern(title + ' ' + jd, marker)
               for rule in include_keywords for marker in markers)


def eligibility_reasons(job_or_listing, *, salary_min_k=None, title_include=(),
                        title_exclude=(), company_exclude=(), blocked_companies=()) -> list[str]:
    def value(key):
        if isinstance(job_or_listing, Mapping):
            return job_or_listing.get(key) or ''
        return getattr(job_or_listing, key, '') or getattr(job_or_listing, 'extra', {}).get(key) or ''

    salary, title, company = value('salary'), value('title'), value('company')
    reasons = []
    if salary_min_k is not None:
        if is_part_time_salary(salary):
            reasons.append('part_time_salary')
        floor = parse_monthly_salary_lower_k(salary)
        if floor is not None and floor < salary_min_k:
            reasons.append('salary_below_min')
    if _contains(title, title_exclude):
        reasons.append('title_excluded')
    if not matches_target_role(title, value('jd'), title_include):
        reasons.append('role_not_matched')
    if _contains(company, company_exclude):
        reasons.append('company_excluded')
    if _contains(company, blocked_companies):
        reasons.append('company_blocked')
    return reasons


def city_priority_rank(city: str, preferred_cities: Sequence[str]) -> int:
    return 0 if _contains(city or '', preferred_cities) else 1
