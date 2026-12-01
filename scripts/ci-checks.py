"""Single command definition for Actions and local ops CI (no live data)."""
import argparse
import os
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
        ['uv', 'venv', str(scratch / 'wheel-venv')] + (['--python', python] if python else []),
    ]
    lint = [['uvx', '--from', 'ruff==0.14.6', 'ruff', 'check', '--select',
             'E9,F63,F7,F82', 'mcp/job_agent', 'mcp/server.py', 'scripts', '.github/scripts']]
    return (offline if section in ('all', 'offline') else []) + (lint if section in ('all', 'lint') else [])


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
        for command in commands(root, scratch, args.python, args.section):
            print('+ ' + ' '.join(command), flush=True)
            subprocess.run(command, check=True, stdin=subprocess.DEVNULL)
        if args.section != 'lint':
            wheel_python = scratch / 'wheel-venv/bin/python'
            subprocess.run(['uv', 'pip', 'install', '--python', str(wheel_python),
                            *map(str, (scratch / 'dist').glob('*.whl'))], check=True)
            subprocess.run([str(wheel_python), str(root / 'scripts/ci-package-smoke.py')], cwd=scratch, check=True)
            subprocess.run([str(scratch / 'wheel-venv/bin/job-agent'), '--help'], cwd=scratch, check=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
