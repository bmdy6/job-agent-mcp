"""Validate monitor settings while allowing independent delivery/collection upgrades."""
from difflib import get_close_matches

from job_agent.config import Settings, load_config_data
from job_agent.config.collect import CollectSettings
from job_agent.config.engine import EngineSettings, PlatformSettings
from job_agent.config.monitor import MonitorSettings as MonitorSettings
from job_agent.config.ops import OpsSettings


# Draft facts, model settings and notification/alert settings are also consumed.
MONITOR_SECTIONS = (
    'notify', 'browser', 'scoring', 'llm', 'profile', 'prompts', 'qa',
    'greetings', 'observability', 'engine', 'ops', 'collect', 'tiering', 'tailor',
)


def _select(data, path, model, fields):
    if not isinstance(data, dict):
        raise ValueError(f'{path} must be a mapping')
    # Existing non-monitor keys and unrelated future keys are compatible.
    # An unknown near-match to a monitor key must not silently use a default.
    for key in data.keys() - model.model_fields.keys():
        if isinstance(key, str):
            candidates = [field for field in fields if abs(len(field) - len(key)) <= 1]
            matches = get_close_matches(key, candidates, n=1, cutoff=0.82)
            if matches:
                raise ValueError(f'Check spelling of {path}.{matches[0]}')
    return {key: data[key] for key in fields if key in data}


def _select_monitor(data):
    selected = _select(data, 'settings', Settings, MONITOR_SECTIONS)
    engine = _select(selected.pop('engine', {}), 'engine', EngineSettings,
                     ('monitor', 'task_space_name', 'timezone', 'platforms'))
    if 'platforms' in engine:
        platforms = engine['platforms']
        if not isinstance(platforms, dict):
            raise ValueError('engine.platforms must be a mapping')
        tailoring = selected.get('tailor', {})
        fields = ('rate', 'daily_limit', 'interval_seconds', 'expected_account_type')
        if isinstance(tailoring, dict) and tailoring.get('enabled') is True:
            fields += ('greeting_max_length', 'greeting_mode')
        engine['platforms'] = {
            name: _select(options, 'engine.platforms entry', PlatformSettings,
                          fields)
            for name, options in platforms.items()
        }
    if engine:
        selected['engine'] = engine

    ops = _select(selected.pop('ops', {}), 'ops', OpsSettings, ('rules',))
    if ops:
        selected['ops'] = ops

    collect = selected.pop('collect', {})
    if isinstance(collect, dict):
        collect = _select(collect, 'collect', CollectSettings, ('task_space_name',))
        if collect:
            selected['collect'] = collect
    return selected


def load_settings():
    config = Settings.model_validate(load_config_data(select=_select_monitor))
    return config, config.engine.monitor
