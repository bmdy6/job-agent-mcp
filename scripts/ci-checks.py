"""Single command definition for Actions and local ops CI (no live data)."""
import argparse
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile


def commands(root, scratch, python=None, section='all'):
    uv = ['uv', 'run', '--project', 'mcp', '--frozen', 'python']
    offline = [
        ['uv', 'sync', '--project', 'mcp', '--frozen'] + (['--python', python] if python else []),
        uv + ['.github/scripts/check_example_config.py'],
        uv + ['-m', 'unittest', 'discover', '-s', 'mcp/tests', '-t', 'mcp', '-v'],
        uv + ['-m', 'unittest', 'discover', '-s', '.github/tests', '-v'],
        uv + ['.github/scripts/check_docs.py'],
        uv + ['.github/scripts/check_public_hygiene.py'],
        uv + ['examples/offline-demo.py'],
        ['uv', 'build', '--project', 'mcp', '--out-dir', str(scratch / 'dist')],
    ]
    lint = [['uvx', '--from', 'ruff==0.14.6', 'ruff', 'check', '--select',
             'E9,F63,F7,F82', 'mcp/job_agent', 'mcp/server.py', 'scripts', '.github/scripts']]
    return (offline if section in ('all', 'offline') else []) + (lint if section in ('all', 'lint') else [])


def offline_blocks(root):
    text = (root / 'docs/en/offline.md').read_text()
    blocks = re.findall(r'<!-- ci-offline -->\s*```sh\n(.*?)```', text, flags=re.S)
    if len(blocks) != 2:
        raise ValueError('Expected two documented offline command blocks')
    return '\n'.join(blocks)


def documentation_smoke(root, scratch, env):
    code = offline_blocks(root) + '\ntest -s "$JOB_AGENT_HOME/dashboard.html"\n'
    code += "uv run --project mcp python -c \"from job_agent.service.read_tools import search_jobs; assert search_jobs(query='Agent')['total'] == 1\""
    # Run exactly the checked-in commands in one shell; never eval fetched text.
    subprocess.run(['bash', '-euo', 'pipefail', '-c', code], cwd=root,
                   env={**env, 'TMPDIR': str(scratch)},
                   check=True, timeout=90, stdin=subprocess.DEVNULL)


def package_smoke(root, scratch, python, env):
    for suffix, name in (('*.whl', 'wheel'), ('*.tar.gz', 'sdist')):
        artifacts = list((scratch / 'dist').glob(suffix))
        if len(artifacts) != 1:
            raise ValueError(f'Expected one fixed {name} artifact')
        venv = scratch / (name + '-venv')
        subprocess.run(['uv', 'venv', str(venv)] + (['--python', python] if python else []),
                       check=True, env=env)
        installed = venv / 'bin/python'
        subprocess.run(['uv', 'pip', 'install', '--python', str(installed), str(artifacts[0])],
                       cwd=scratch, env=env, check=True)
        subprocess.run([str(installed), '-I', str(root / 'scripts/ci-package-smoke.py')],
                       cwd=scratch, env=env, check=True, timeout=90)
        subprocess.run([str(venv / 'bin/job-agent'), '--help'], cwd=scratch, env=env, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--section', choices=['all', 'offline', 'lint'], default='all')
    parser.add_argument('--python')
    args = parser.parse_args()
    root = Path.cwd()
    if not os.environ.get('JOB_AGENT_HOME') or os.environ.get('JOB_AGENT_TESTING') != '1':
        raise ValueError('CI requires isolated JOB_AGENT_HOME and JOB_AGENT_TESTING=1')
    with tempfile.TemporaryDirectory(prefix='job-agent-ci-') as tmp:
        scratch = Path(tmp)
        env = {k: v for k, v in os.environ.items() if k not in {'PYTHONPATH', 'PYTHONHOME'}}
        for command in commands(root, scratch, args.python, args.section):
            print('+ ' + ' '.join(command), flush=True)
            subprocess.run(command, env=env, check=True, stdin=subprocess.DEVNULL)
        if args.section != 'lint':
            documentation_smoke(root, scratch, env)
            package_smoke(root, scratch, args.python, env)
    return 0


if __name__ == '__main__':
    sys.exit(main())
