"""Local, opt-in preference checks. Missing evidence can hold a delivery."""
import re
import unicodedata
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field
from job_agent.domain.eligibility import eligibility_reasons, parse_monthly_salary_lower_k, is_part_time_salary

Money = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class FitPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    allowed_cities: list[Annotated[str, Field(min_length=1, pattern=r'\S')]] = Field(default_factory=list)
    excluded_employers: list[str] = Field(default_factory=list)
    excluded_terms: list[str] = Field(default_factory=list)
    min_k_by_area: dict[str, Money] = Field(default_factory=dict)
    default_min_k: Money | None = None
    max_floor_k: Money | None = None
    exclude_from_years: int | None = Field(default=None, ge=1)
    exclude_java_fullstack: bool = False
    require_weekends: bool = False
    require_jd: bool = False
    review_jd_terms: list[str] = Field(default_factory=list)


def compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or '').casefold())


def weekend(title, jd):
    text = compact(title + ' ' + jd)
    if re.search(r'不保证双休|不固定双休|非双休|无双休|不双休|单双休|单休|大小周|大小休|做[六6]休[一1]', text):
        return 'no'
    if re.search(r'双休|周末休息|周六[、和及与]?周日休息', text):
        return 'yes'
    return 'unknown'


def minimum_years(experience, jd):
    match = re.match(r'(\d+)(?:[-~～–至]|\+|年(?!以下|以内))', compact(experience))
    years = int(match[1]) if match else 0
    normalized = re.sub(r'(\d)\s*[-‐–—~～到至]\s*(?=\d)', r'\1-', jd)
    for m in re.finditer(r'(?<![\d\-–‐~～到至.])(\d+)年(?:及)?以上(?!优先)([^。；;，,]{0,18}经验)', compact(normalized)):
        if '优先' not in m.string[m.start():m.end()+2]:
            years = max(years, int(m[1]))
    return years


def city_block(city, title, jd, allowed):
    """Require an explicit city, never infer it from employer or search origin."""
    if not allowed:
        return None
    names = {name.strip().casefold().removesuffix('市') for name in allowed}
    address = unicodedata.normalize('NFKC', city).casefold().strip()
    if not address:
        return 'unknown_city'
    if re.search(r'[/、,;|或+]', address):
        return 'ambiguous_city'
    root = re.split(r'[\s·\-—(]', address, maxsplit=1)[0].removesuffix('市')
    if root not in names:
        return 'outside_city'
    # Hold conflicting or ambiguous explicit worksite declarations for review.
    for part in (title, jd):
        text = unicodedata.normalize('NFKC', part).casefold()
        for match in re.finditer(r'(?:工作地点|工作地址|上班地址|办公地点|工作城市|工作地|(?<![a-z])base(?![a-z]))\s*[:为在]?\s*([^\n。;]{1,60})', text):
            place = match[1].strip()
            if not place.startswith(root) or re.search(r'[/、或]', place):
                return 'location_conflict'
    return None


def check_fit(row, policy, *, listing=False):
    """Return the first blocker. Unknown fields on a listing allow detail fetch."""
    if policy is None:
        return None
    if not isinstance(row, dict):
        row = {**getattr(row, 'extra', {}), **{k: v for k, v in vars(row).items() if v}}
    company, title, city, salary, jd, experience = (
        row.get(k) or '' for k in ('company', 'title', 'city', 'salary', 'jd', 'experience'))
    if reason := city_block(city, title, jd, policy.allowed_cities):
        return reason
    if any(compact(t) and compact(t) in compact(company) for t in policy.excluded_employers):
        return 'excluded_employer'
    text = compact(title + ' ' + jd)
    terms = re.sub(r'(?:非|不是|无|拒绝|不接受)(?:外包|驻场|派遣)', '', text)
    if any(compact(t) and compact(t) in terms for t in policy.excluded_terms):
        return 'excluded_term'
    if policy.exclude_from_years and minimum_years(experience, jd) >= policy.exclude_from_years:
        return 'experience_floor'
    if policy.exclude_java_fullstack and '全栈' in text:
        required = re.search(r'java(?!script)', compact(title)) and '全栈' in compact(title)
        optional = re.search(r'python|任选|任一', compact(title))
        if (required and not optional) or re.search(
                r'负责java后端|精通java等|熟练掌握java[，,。]', compact(jd)):
            return 'java_fullstack'
    low = parse_monthly_salary_lower_k(salary)
    area = max((k for k in policy.min_k_by_area if k.strip() and k in city), key=len, default=None)
    floor = policy.min_k_by_area.get(area, policy.default_min_k)
    if floor is not None or policy.max_floor_k is not None:
        if is_part_time_salary(salary):
            return 'non_monthly'
        if low is not None and floor is not None and low < floor:
            return 'below_floor'
        if low is not None and policy.max_floor_k is not None and low > policy.max_floor_k:
            return 'above_floor'
        if low is None and not listing:
            return 'unknown_salary'
    if policy.require_weekends:
        state = weekend(title, jd)
        if state == 'no':
            return 'not_weekends'
        if state == 'unknown' and not listing:
            return 'unknown_weekends'
    if policy.require_jd and not listing and not jd.strip():
        return 'missing_jd'
    return None


def screen(job, settings):
    """Static daily eligibility only. Delivery history and freshness are separate."""
    reasons = eligibility_reasons(job, salary_min_k=settings.salary_min_k,
                                  title_include=settings.title_include,
                                  title_exclude=settings.title_exclude,
                                  company_exclude=settings.company_exclude)
    policy = getattr(settings, 'fit', None)
    review = (policy and reasons == ['role_not_matched'] and
              any(compact(t) and compact(t) in compact(job.get('jd')) for t in policy.review_jd_terms))
    if reasons and not review:
        return reasons[0]
    jd = (job.get('jd') or '').casefold()
    for phrase in settings.jd_exclude_ignore:
        if phrase.strip():
            jd = jd.replace(phrase.casefold(), '')
    if any(w.strip() and w.casefold() in jd for w in settings.jd_exclude):
        return 'jd_excluded'
    low = parse_monthly_salary_lower_k(job.get('salary') or '')
    if settings.salary_floor_max_k is not None and low is not None and low > settings.salary_floor_max_k:
        return 'salary_floor_too_high'
    reason = check_fit(job, policy)
    if review and reason in (None, 'unknown_weekends', 'unknown_salary'):
        return 'review_role'
    return reason
