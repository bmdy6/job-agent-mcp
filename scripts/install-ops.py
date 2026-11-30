#!/usr/bin/env python3
"""Install a local ops poller; --dry-run only prints a plist, never calls launchctl."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess


def make_plist(home,config):
    current=home/'runtime/current'
    return dict(Label=config.deploy.label_prefix+'.job-agent-ops',
        ProgramArguments=[str(current/'.venv/bin/python'),str(current/'scripts/ops-launch.py')],
        WorkingDirectory=str(current),StartInterval=config.ops.poll_seconds,RunAtLoad=True,
        StartCalendarInterval=[dict(Hour=int(t[:2]),Minute=int(t[3:]))
            for t in sorted(set(config.ops.check_times+config.ops.reply_times))],
        EnvironmentVariables=dict(JOB_AGENT_HOME=str(home),PATH=str(Path.home()/'.local/bin')+':/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'),
        StandardOutPath=str(home/'ops.log'),StandardErrorPath=str(home/'ops.log'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home',type=Path,default=Path(os.environ.get('JOB_AGENT_HOME','~/.job-agent')).expanduser())
    parser.add_argument('--agents-dir',type=Path,default=Path('~/Library/LaunchAgents').expanduser())
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    os.environ['JOB_AGENT_HOME']=str(args.home.resolve())
    from job_agent.config import load_config
    data=make_plist(args.home.resolve(),load_config())
    encoded=plistlib.dumps(data)
    if args.dry_run:
        print(encoded.decode()); return 0
    args.agents_dir.mkdir(parents=True,exist_ok=True)
    dest=args.agents_dir/(data['Label']+'.plist')
    dest.write_bytes(encoded)
    domain=f'gui/{os.getuid()}'
    subprocess.run(['launchctl','bootout',domain+'/'+data['Label']],capture_output=True)
    subprocess.run(['launchctl','bootstrap',domain,str(dest)],check=True)
    print('installed '+str(dest))
    return 0


if __name__=='__main__': raise SystemExit(main())
