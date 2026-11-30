#!/usr/bin/env python3
"""Reuse the existing credential loader, executing only the deterministic ops poll."""
import importlib.util
import os
from pathlib import Path
import sys


def main():
    runtime=Path(__file__).resolve().parents[1]
    spec=importlib.util.spec_from_file_location('monitor_launch',runtime/'scripts/monitor-launch.py')
    launcher=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    original=os.execve
    def execute(executable,argv,env):
        env['PATH']=str(Path.home()/'.local/bin')+':/opt/homebrew/bin:'+env.get('PATH','/usr/bin:/bin')
        original(executable,[executable,'ops','poll'],env)
    launcher.os.execve=execute
    launcher.main()


if __name__=='__main__':
    try: main()
    except Exception as error:
        print('ops launcher failed error_type='+type(error).__name__,file=sys.stderr)
        sys.exit(1)
