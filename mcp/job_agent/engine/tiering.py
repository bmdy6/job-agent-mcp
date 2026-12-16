"""Explainable, deterministic bonuses. Salary outside the full band stays A."""
import math
from job_agent.domain.job_facts import extract_facts, salary_band
from job_agent.platforms.signals import activity


def manual_match(job, settings, tier_score):
    from job_agent.domain.fit import city_sites
    policy = settings.manual_application
    return (policy.enabled and tier_score >= policy.min_tier_score
            and not city_sites(job.get('city')).isdisjoint(
                name.strip().casefold().removesuffix('市') for name in policy.cities))


def evaluate(job, settings, *, base_score=None):
    base = base_score if base_score is not None else job.get('legacy_score', 0)
    base = float(base or 0)
    if not math.isfinite(base):
        base = 0.0
    breakdown = {'jd_score': base}
    points = []
    facts = extract_facts(job)
    band = facts.salary_band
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
        if facts.weekend_status == 'yes':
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
