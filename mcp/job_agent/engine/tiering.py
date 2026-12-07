"""Explainable, deterministic bonuses. Salary outside the full band stays A."""
import math
import re
from job_agent.domain.eligibility import parse_monthly_salary_lower_k
from job_agent.platforms.signals import activity


def salary_band(salary):
    low = parse_monthly_salary_lower_k(salary or '')
    if low is None:
        return None
    match = re.search(r'(\d+(?:\.\d+)?)\s*(k|千|万|元)?\s*[-~～—至]\s*(\d+(?:\.\d+)?)\s*(k|千|万|元)',
                      salary.replace(',', '').lower())
    high = low
    if match:
        multiplier = {'k': 1, '千': 1, '万': 10, '元': .001}
        low = float(match[1]) * multiplier[match[2] or match[4]]
        high = float(match[3]) * multiplier[match[4]]
        if '/年' in salary or '年薪' in salary:
            low /= 12
            high /= 12
    return (low, high) if high >= low else None


def evaluate(job, settings, *, base_score=None):
    base = base_score if base_score is not None else job.get('legacy_score', 0)
    base = float(base or 0)
    if not math.isfinite(base):
        base = 0.0
    breakdown = {'jd_score': base}
    points = []
    band = salary_band(job.get('salary') or '')
    spot = settings.salary_sweet_spot
    sweet = band is not None and spot.min_k <= band[0] <= band[1] <= spot.max_k

    def add(rule, bonus, evidence):
        breakdown[rule] = float(bonus)
        points.append({'rule': rule, 'bonus': float(bonus), 'evidence': evidence})

    if settings.enabled:
        city = job.get('city') or ''
        cities = [(word, bonus) for word, bonus in settings.city_bonuses.items() if word.strip() and word in city]
        if cities:
            word, bonus = max(cities, key=lambda item: item[1])
            add('city', bonus, word)
        if sweet:
            add('salary_sweet_spot', spot.bonus, list(band))
        # Company-name/attribute evidence only; a JD mentioning a foreign client
        # is not proof that the hiring company is foreign owned.
        company = ' '.join(str(job.get(k) or '') for k in ('company', 'company_type', 'company_intro'))
        foreign = next((w for w in settings.foreign_companies if w.strip() and w.casefold() in company.casefold()), None)
        if foreign:
            add('foreign_company', settings.foreign_company_bonus, foreign)
        jd = job.get('jd') or ''
        if re.search(r'(?<!非)(?<!无)双休|周末双休|周六[、和及与]?周日休息', jd) and not re.search(r'非双休|无双休|不双休|单双休|单休|大小周', jd):
            add('weekend', settings.weekend_bonus, '双休')
        raw = job.get('hr_activity_raw') or job.get('hr_activity') or 'unknown'
        normalized = activity(raw)
        if normalized == 'unknown':
            normalized = job.get('hr_activity') or 'unknown'
        bonuses = [v for k, v in settings.hr_activity_bonuses.items()
                   if k == raw or k == normalized or activity(k) == normalized != 'unknown']
        if bonuses:
            add('hr_activity', max(bonuses), normalized)
    total = sum(breakdown.values())
    return {'tier_score': total, 'tier': 'S' if settings.enabled and sweet and total >= settings.s_tier_min_score else 'A',
            'match_points': points, 'score_breakdown': breakdown, 'salary_in_sweet_spot': sweet}
