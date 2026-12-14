"""Extract shared facts from a stored job or a platform listing."""
from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Literal
import unicodedata


WeekendStatus = Literal['yes', 'no', 'unknown']
_WEEKEND_NO = re.compile(r'不保证双休|不固定双休|非双休|无双休|不双休|单双休|单休|大小周|大小休|做[六6]休[一1]')
_WEEKEND_YES = re.compile(r'双休|周末休息|周六[、和及与]?周日休息|做[五5]休[二2]')
_SALARY_UNIT = {'k': 1, '千': 1, '万': 10, '元': .001}


@dataclass(frozen=True)
class JobFacts:
    weekend_status: WeekendStatus
    weekend_evidence: str
    salary_band: tuple[float, float] | None
    salary_low_k: float | None
    is_part_time: bool
    min_years: int
    city_root: str
    work_district: str


def compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or '').casefold())


def _weekend_evidence(*parts) -> tuple[WeekendStatus, str]:
    texts = [compact(part) for part in parts]
    for status, pattern in (('no', _WEEKEND_NO), ('yes', _WEEKEND_YES)):
        for text in texts:
            if match := pattern.search(text):
                return status, match[0]
    return 'unknown', ''


def weekend(title, jd):
    return _weekend_evidence(title + ' ' + jd)[0]


def minimum_years(experience, jd):
    match = re.match(r'(\d+)(?:[-~～–至]|\+|年(?!以下|以内))', compact(experience))
    years = int(match[1]) if match else 0
    normalized = re.sub(r'(\d)\s*[-‐–—~～到至]\s*(?=\d)', r'\1-', jd)
    for m in re.finditer(r'(?<![\d\-–‐~～到至.])(\d+)年(?:及)?以上(?!优先)([^。；;，,]{0,18}经验)', compact(normalized)):
        if '优先' not in m.string[m.start():m.end()+2]:
            years = max(years, int(m[1]))
    return years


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
    value = float(match[1]) * _SALARY_UNIT[match[2]]
    if '/年' in text or '年薪' in text:
        value /= 12
    return value


def _salary_band(salary, low):
    if low is None:
        return None
    match = re.search(r'(\d+(?:\.\d+)?)\s*(k|千|万|元)?\s*[-~～—至]\s*(\d+(?:\.\d+)?)\s*(k|千|万|元)',
                      salary.replace(',', '').lower())
    high = low
    if match:
        low = float(match[1]) * _SALARY_UNIT[match[2] or match[4]]
        high = float(match[3]) * _SALARY_UNIT[match[4]]
        if '/年' in salary or '年薪' in salary:
            low /= 12
            high /= 12
    return (low, high) if high >= low else None


def salary_band(salary):
    return _salary_band(salary, parse_monthly_salary_lower_k(salary or ''))


def _labels(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def extract_facts(job) -> JobFacts:
    """Read only supplied fields. Negative weekend evidence overrides positive evidence."""
    def value(key):
        if isinstance(job, Mapping):
            return job.get(key) or ''
        return getattr(job, key, '') or getattr(job, 'extra', {}).get(key) or ''

    title, jd, salary = (value(key) for key in ('title', 'jd', 'salary'))
    state, evidence = _weekend_evidence(title + ' ' + jd, *_labels(value('tags')), *_labels(value('welfare')))
    low = parse_monthly_salary_lower_k(salary)
    city = unicodedata.normalize('NFKC', value('city')).strip()
    root, *district = re.split(r'[\s·\-—(]+', city, maxsplit=1)
    return JobFacts(
        weekend_status=state, weekend_evidence=evidence,
        salary_band=_salary_band(salary, low), salary_low_k=low, is_part_time=is_part_time_salary(salary),
        min_years=minimum_years(value('experience'), jd), city_root=root.removesuffix('市'),
        work_district=value('work_district') or (district[0].rstrip(')').strip() if district else ''),
    )
