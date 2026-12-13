"""Pure, non-mutating expansion of concise settings into canonical sections."""
from copy import deepcopy


def deep_merge(base, override):
    """Mappings merge recursively; explicit scalars, nulls and lists replace."""
    result = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _mapping(value, name, allowed):
    if not isinstance(value, dict):
        raise ValueError(f'{name} must be a mapping')
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(f'Unknown {name} keys: {sorted(unknown, key=str)}')
    return value


def expand_shorthand(data):
    if not isinstance(data, dict):
        return data
    data = deepcopy(data)
    defaults = {}
    engine_filters = {'fit', 'salary_min_k', 'salary_floor_max_k', 'title_include', 'title_exclude',
                      'company_exclude', 'jd_exclude', 'jd_exclude_ignore'}
    collect_filters = {'fit', 'salary_min_k', 'title_include', 'title_exclude', 'company_exclude', 'blocked_companies'}
    if 'filters' in data:
        filters = _mapping(data.pop('filters'), 'filters', engine_filters | collect_filters | {'keywords', 'cities'})
        defaults['collect'] = {k: v for k, v in filters.items() if k in {'keywords', 'cities'}}
        defaults['collect']['filters'] = {k: v for k, v in filters.items() if k in collect_filters}
        defaults['engine'] = {k: v for k, v in filters.items() if k in engine_filters}
    for section, routes in {
        'greeting': {'default': ('engine', 'default_greeting'), 'short': ('engine', 'short_greeting'),
                     'prepend_hr_name': ('engine', 'prepend_hr_name')},
        'schedule': {'daily_enabled': ('daily', 'enabled'), 'deliver_enabled': ('daily', 'deliver_enabled'),
                     'collect_enabled': ('daily', 'collect_enabled'), 'continuous': ('daily', 'continuous'),
                     'weekend_daily_limit': ('engine', 'weekend_daily_limit'), 'day_limits': ('engine', 'day_limits')},
    }.items():
        if section in data:
            values = _mapping(data.pop(section), section, routes.keys())
            for key, value in values.items():
                target, field = routes[key]
                defaults.setdefault(target, {})[field] = value
    if isinstance(data.get('platforms'), dict):
        from job_agent.platforms.spec import PLATFORMS
        platforms = _mapping(data.pop('platforms'), 'platforms', set(PLATFORMS))
        engine_keys = {'enabled', 'attachment_name', 'greeting', 'daily_limit', 'rate'}
        collect_keys = {'enabled', 'keywords', 'daily_page_limit', 'city_codes'}
        for platform, options in platforms.items():
            _mapping(options, f'platforms.{platform}', engine_keys | collect_keys)
            for target, keys in (('engine', engine_keys), ('collect', collect_keys)):
                defaults.setdefault(target, {}).setdefault('platforms', {})[platform] = {
                    k: v for k, v in options.items() if k in keys}
    return deep_merge(defaults, data)
