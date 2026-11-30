"""Validate only monitor-owned settings in the shared configuration.

Consumed sections: browser, notify, scoring (legacy provider), llm (named models
and budgets), profile/prompts, qa, greetings (draft facts), observability and ops
rules (alerts). Engine owns monitor/timezone, shared rate and account constraints;
collection/delivery task spaces are retained for dedicated-space validation.

Collection/delivery may deploy a newer schema independently. Their settings must
neither block a read-only monitor nor be rewritten by its installer.
"""
from job_agent.config import Settings, load_config_data
from job_agent.config.monitor import MonitorSettings


def load_settings():
    data = load_config_data()
    if not isinstance(data.get('engine', {}), dict):
        raise ValueError('engine must be a mapping')
    # Still validate all monitor/browser/notification keys strictly, including
    # dedicated-space constraints. Do not ignore typos in settings we consume.
    selected = {key: data[key] for key in ('notify', 'browser', 'scoring', 'llm', 'profile', 'prompts', 'qa', 'greetings', 'observability') if key in data}
    selected['engine'] = {key: data['engine'][key] for key in ('monitor', 'task_space_name', 'timezone')
                          if key in data.get('engine', {})}
    # Alert routing consumes ops rules, not the automated repair controller.
    ops = data.get('ops', {})
    if not isinstance(ops, dict):
        raise ValueError('ops must be a mapping')
    if 'rules' in ops:
        selected['ops'] = {'rules': ops['rules']}
    collect=data.get('collect',{})
    if isinstance(collect,dict) and 'task_space_name' in collect:
        selected['collect']={'task_space_name':collect['task_space_name']}
    platforms = data.get('engine', {}).get('platforms', {})
    if not isinstance(platforms, dict) or any(not isinstance(v, dict) for v in platforms.values()):
        raise ValueError('engine.platforms and platform settings must be mappings')
    # Keep delivery-only fields outside this compatibility view.
    selected['engine']['platforms'] = {
        name: {k: v for k, v in options.items()
               if k in {'rate', 'daily_limit', 'interval_seconds', 'expected_account_type'}}
        for name, options in platforms.items()}
    config = Settings.model_validate(selected)
    return config, config.engine.monitor
