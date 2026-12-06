"""Collection adapter for shared hard eligibility rules."""
from job_agent.domain.eligibility import eligibility_reasons, parse_monthly_salary_lower_k


def salary_lower_k(text):
    return parse_monthly_salary_lower_k(text)


def filter_reasons(listing, settings):
    return eligibility_reasons(listing, salary_min_k=settings.salary_min_k,
                               title_include=getattr(settings, 'title_include', ()),
                               title_exclude=settings.title_exclude,
                               company_exclude=settings.company_exclude,
                               blocked_companies=settings.blocked_companies)
