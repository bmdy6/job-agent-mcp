"""Shared account-default and application greeting contract; no browser effects."""
from job_agent.platforms.greeting import normalize_whitespace, utf16_length

MAX_UTF16_UNITS = 200
DEFAULT_NOTICE = '由站点账户默认招呼语发送（需与本地短文案保持同步）；本地文案为期望值，未核验站点当前设置或实际发送文本。'


def validation_reason(text, maximum=MAX_UTF16_UNITS):
    if not normalize_whitespace(text):
        return 'empty_greeting'
    if utf16_length(text) > min(maximum, MAX_UTF16_UNITS):
        return 'editor_length_exceeded'
    return ''


def validate_greeting(text, maximum=MAX_UTF16_UNITS):
    reason = validation_reason(text, maximum)
    if reason:
        raise ValueError('招呼语为空或超长；智联上限200 UTF-16单位（或配置的更低上限）；拒绝截断')


def comparison(current, desired):
    """Safe diagnostics contain no greeting body or inferred send receipt."""
    status = ('invalid_desired' if validation_reason(desired) else
              'invalid_current' if validation_reason(current) else
              'match' if normalize_whitespace(current) == normalize_whitespace(desired) else 'drift')
    return {'status': status, 'platform_cap': MAX_UTF16_UNITS,
            'current_utf16_units': utf16_length(current),
            'desired_utf16_units': utf16_length(desired)}
