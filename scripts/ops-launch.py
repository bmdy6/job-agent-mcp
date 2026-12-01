#!/usr/bin/env python3
"""Reuse the existing credential loader, executing only the deterministic ops poll."""
import importlib.util
import logging
from logging.handlers import RotatingFileHandler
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
        env['JOB_AGENT_OPS_SCHEDULED']='1'
        original(executable,[executable,'ops','poll'],env)
    launcher.os.execve=execute
    launcher.main()


if __name__=='__main__':
    try: main()
    except Exception as error:
        home=Path(os.environ.get('JOB_AGENT_HOME','~/.job-agent')).expanduser()
        folder=home/'logs'
        folder.mkdir(parents=True,exist_ok=True)
        handler=RotatingFileHandler(folder/'ops-launcher.log',maxBytes=5_000_000,backupCount=5,encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger=logging.getLogger('ops-launcher')
        logger.addHandler(handler)
        logger.error('ops launcher failed error_type=%s',type(error).__name__)
        handler.close()
        sys.exit(1)
