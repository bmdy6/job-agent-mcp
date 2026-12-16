"""Local, opt-in preference checks. Missing evidence can hold a delivery."""
import re
import unicodedata
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field
from job_agent.domain.eligibility import eligibility_reasons
from job_agent.domain.job_facts import compact, extract_facts, minimum_years, parse_monthly_salary_lower_k, weekend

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


def city_root(city):
    address = unicodedata.normalize('NFKC', city or '').casefold().strip()
    if re.search(r'[/、,;|或+]', address):
        return ''
    return re.split(r'[\s·・\-—(]', address, maxsplit=1)[0].removesuffix('市')


def city_sites(city):
    root = city_root(city)
    sites = {root} if root else set()
    if root == '苏州':
        parts = re.split(r'[\s·・\-—(]+', unicodedata.normalize('NFKC', city).strip())
        if len(parts) > 1 and parts[1].removesuffix('市') in {'昆山', '太仓', '常熟', '张家港'}:
            sites.add(parts[1].removesuffix('市'))
    return sites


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
    sites = city_sites(address) & names
    if not sites or city_root(address) not in names:
        return 'outside_city'
    # Only explicitly allowed sites on this listing can clear a worksite check.
    for part in (title, jd):
        text = unicodedata.normalize('NFKC', part).casefold()
        for match in re.finditer(r'(?:工作地点|工作地址|上班地址|办公地点|工作城市|工作地|(?<![a-z])base(?![a-z]))\s*[:为在]?\s*([^\n。;]{1,60})', text):
            place = match[1].strip()
            if not place.startswith(tuple(sites)) or re.search(r'[/、或]', place):
                return 'location_conflict'
    return None


def check_fit(row, policy, *, listing=False):
    """Return the first blocker. Unknown fields on a listing allow detail fetch."""
    if policy is None:
        return None
    if not isinstance(row, dict):
        row = {**getattr(row, 'extra', {}), **{k: v for k, v in vars(row).items() if v}}
    company, title, city, jd = (row.get(k) or '' for k in ('company', 'title', 'city', 'jd'))
    if reason := city_block(city, title, jd, policy.allowed_cities):
        return reason
    if any(compact(t) and compact(t) in compact(company) for t in policy.excluded_employers):
        return 'excluded_employer'
    text = compact(title + ' ' + jd)
    terms = re.sub(r'(?:非|不是|无|拒绝|不接受)(?:外包|驻场|派遣)', '', text)
    if any(compact(t) and compact(t) in terms for t in policy.excluded_terms):
        return 'excluded_term'
    facts = extract_facts(row)
    if policy.exclude_from_years and facts.min_years >= policy.exclude_from_years:
        return 'experience_floor'
    if policy.exclude_java_fullstack and '全栈' in text:
        required = re.search(r'java(?!script)', compact(title)) and '全栈' in compact(title)
        optional = re.search(r'python|任选|任一', compact(title))
        if (required and not optional) or re.search(
                r'负责java后端|精通java等|熟练掌握java[，,。]', compact(jd)):
            return 'java_fullstack'
    low = facts.salary_low_k
    area = max((k for k in policy.min_k_by_area if k.strip() and k in city), key=len, default=None)
    floor = policy.min_k_by_area.get(area, policy.default_min_k)
    if floor is not None or policy.max_floor_k is not None:
        if facts.is_part_time:
            return 'non_monthly'
        if low is not None and floor is not None and low < floor:
            return 'below_floor'
        if low is not None and policy.max_floor_k is not None and low > policy.max_floor_k:
            return 'above_floor'
        if low is None and not listing:
            return 'unknown_salary'
    if policy.require_weekends:
        state = facts.weekend_status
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
