"""Configurable identity comparison. Platform HR IDs are never compared across sites."""
import re
import unicodedata


from job_agent.config.cooldown import CooldownSettings

CONFIRMED_APPLICATION_REASONS = (
    'application_confirmed_greeting_unknown', 'application_confirmed_attachment_unknown')


def normalize(value, patterns=()):
    value = unicodedata.normalize('NFKC', str(value or '')).casefold().strip()
    for pattern in patterns:
        value = re.sub(pattern, '', value, flags=re.IGNORECASE).strip()
    return re.sub(r'[\s·,，。:：()（）\[\]【】_-]+', '', value)


def same_company(job, prior, settings):
    a = normalize(job.get('company'), settings.company_patterns)
    b = normalize(prior.get('company'), settings.company_patterns)
    return bool(a and b and a == b)


def company_duplicate(job, prior, settings, now):
    return (settings.company_days > 0
            and now - prior['attempted_at'] < settings.company_days * 86400
            and same_company(job, prior, settings))


def duplicate(job, prior, settings, now):
    # Company scope deliberately ignores role, recruiter and platform identity.
    if company_duplicate(job, prior, settings, now):
        return True
    if now - prior['attempted_at'] >= settings.days * 86400:
        return False
    for field, patterns in [('company',settings.company_patterns), ('title',settings.title_patterns)]:
        a,b = normalize(job.get(field),patterns), normalize(prior.get(field),patterns)
        if not a or not b or a != b:
            return False
    a,b = str(job.get('hr_id') or ''), str(prior.get('hr_id') or '')
    if job['platform'] == prior['platform'] and a and b:
        return a == b
    a,b = normalize(job.get('hr_name')), normalize(prior.get('hr_name'))
    return a == b if a and b else True
