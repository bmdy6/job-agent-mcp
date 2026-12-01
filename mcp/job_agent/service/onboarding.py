"""Local-only onboarding; initialization is explicit and never repairs existing data."""
import json
import os
from pathlib import Path
import re
import sys

from job_agent.config import job_agent_home, load_config
from job_agent.service import read_tools as own

STARTER = '''# Local query only. Enable each external capability separately.
browser: {name: ego-lite}
scoring:
  key_source: env
  resume_path: $JOB_AGENT_HOME/resume.md
engine:
  dry_run: true
  live_send_enabled: false
  monitor: {platforms: []}
notify: {enabled: false}
daily: {enabled: false, collect_enabled: false, deliver_enabled: false}
'''


def private_environment():
    """Validate before reading; never include secret content in errors."""
    path = job_agent_home()/'daily.env.json'
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError('daily.env.json must be private (chmod 600), not a symlink')
    try:
        values = json.loads(path.read_text())
        if not isinstance(values, dict) or any(
                not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k) or not isinstance(v, str)
                for k, v in values.items()):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise ValueError('daily.env.json must contain an environment string mapping') from None
    return values


def doctor(*, live_probe=False, platforms=None):
    checks = {}
    config = None
    try:
        config = load_config()
        checks['config'] = {'ok': (job_agent_home()/'config.yaml').is_file()}
    except (ValueError, OSError) as exc:
        checks['config'] = {'ok': False, 'reason': type(exc).__name__}
    if config is not None:
        checks.update(own.setup_checks(live_probe=live_probe, platforms=platforms)
                      if live_probe or platforms else own.setup_checks())
    try:
        private_environment()
        checks['private_environment'] = {'ok': True, 'required': False}
    except (ValueError, OSError) as exc:
        checks['private_environment'] = {'ok': False, 'required': False,
            'reason': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
    import job_agent.user_data as data
    try:
        checks['experience'] = {'ok': bool(data.experience_list()), 'required': False}
    except (ValueError, OSError) as exc:
        checks['experience'] = {'ok': False, 'required': False, 'reason': type(exc).__name__}
    for check in checks.values():
        check.setdefault('required', True)
        check.setdefault('status', 'not_checked' if check.get('verified') is False else
                         'passed' if check['ok'] else 'failed')
    capabilities = _capabilities(config, checks)
    missing = [k for k, c in checks.items() if c['required'] and not c['ok']]
    from job_agent.service.deployment import status
    return {'ok': not missing, 'missing': missing, 'checks': checks, 'deployment': status(),
            'capabilities': capabilities, 'probe_platforms': list(dict.fromkeys(platforms or [])) if live_probe else []}


def _capabilities(config, checks):
    def capability(required, next_step, *, pending=()):
        missing = [k for k in required if not checks.get(k, {}).get('ok')]
        missing += list(pending)
        return {'ready': not missing, 'required': required, 'missing': missing,
                'next_step': next_step if missing else 'Ready for this capability; external actions still require authorization'}
    base = ['config', 'database']
    result = {'local_query': capability(base, 'Run job-agent init in a new empty JOB_AGENT_HOME')}
    if config is None:
        return {**result, **{name: capability(base, 'Fix the existing config without overwriting it')
                for name in ('collection', 'scoring', 'delivery', 'monitoring', 'notifications')}}
    collecting = [p for p, s in config.collect.platforms.items() if s.enabled]
    delivering = [p for p, s in config.engine.platforms.items() if s.enabled]
    monitoring = config.engine.monitor.platforms
    sessions = checks.get('platform_sessions', {}).get('platforms', {})
    from job_agent.platforms.spec import spec_for
    for name, selected in [('collection', collecting), ('delivery', delivering), ('monitoring', monitoring)]:
        pending = [] if selected else ['enabled_platforms']
        if name == 'collection' and (not config.collect.keywords or not config.collect.cities):
            pending.append('search_keywords_and_cities')
        for p in selected:
            if name != 'collection' or spec_for(p).collection_requires_login:
                if not sessions.get(p, {}).get('ok'):
                    pending.append('session:'+p)
        if name == 'delivery' and (config.engine.dry_run or not config.engine.live_send_enabled):
            pending.append('live_delivery_opt_in')
        result[name] = capability(base+['ego'],
            'Configure this capability, then explicitly probe its platforms; 本人处理登录、验证码与风控', pending=pending)
    result['scoring'] = capability(base+['scoring_credentials', 'resume'],
        'Configure a model credential and UTF-8 resume; paid scoring requires separate authorization')
    channels = [c for c in config.notify.channels.values() if c.enabled]
    pending = [] if config.notify.enabled and channels else ['enabled_notification_channel']
    for channel in channels:
        env_name = channel.bot_token_env if channel.type == 'telegram' else (
            channel.sendkey_env if channel.format == 'serverchan' else channel.url_env)
        if not os.environ.get(env_name) or (channel.type == 'telegram' and not channel.chat_id):
            pending.append('notification_credentials')
    result['notifications'] = capability(base+['private_environment'],
        'Configure a private channel and credentials; this check never sends a test message', pending=pending)
    if 'platform_sessions' in checks:
        checks['platform_sessions']['next_step'] = '显式指定平台进行 live probe；登录、验证码和风控交还本人'
    return result


def initialize():
    home = job_agent_home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(home.iterdir()):
        return {'created': False, 'doctor': doctor()}
    # Exclusive reservation prevents concurrent initializers touching the same database.
    lock = home/'.init-lock'
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        return {'created': False, 'doctor': doctor()}
    try:
        if any(p != lock for p in home.iterdir()):
            return {'created': False, 'doctor': doctor()}
        def write(name, content):
            fd = os.open(home/name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as stream:
                stream.write(content)
        write('config.yaml', STARTER)
        from job_agent.store import Store
        with Store():
            pass
        package_root = str(Path(__file__).resolve().parents[2])
        launcher = f'''# Generated local MCP launcher. Paths are bound at initialization.
import os, sys
os.environ['JOB_AGENT_HOME'] = {str(home)!r}
sys.path.insert(0, {package_root!r})
from job_agent.service.onboarding import private_environment, doctor
for name, value in private_environment().items():
    if name != 'JOB_AGENT_HOME':
        os.environ.setdefault(name, value)
if sys.argv[1:] == ['--check']:
    import json
    print(json.dumps(doctor()))
else:
    from job_agent.server import mcp
    mcp.run(transport='stdio')
'''
        write('mcp-launch.py', launcher)
        server = {'command': sys.executable, 'args': [str(home/'mcp-launch.py')]}
        write('mcp-clients.json', json.dumps({'codex': server, 'claude': server}, indent=2)+'\n')
        write('CLIENTS.md', 'Use the absolute command and args from mcp-clients.json.\n'
              'Codex: put them in [mcp_servers.job-agent] in config.toml.\n'
              'Claude: put them in mcpServers.job-agent in your MCP JSON config.\n'
              'Restart the client after upgrading or moving the interpreter/project.\n'
              'Optional daily.env.json must be chmod 600; process environment wins.\n'
              'No background services are installed or started.\n')
    finally:
        lock.rmdir()
    return {'created': True, 'doctor': doctor()}
