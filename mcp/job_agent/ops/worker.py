"""Detached fixer supervisor. No shell interpolation; stdin is /dev/null."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def main():
    from job_agent.store import Store
    from job_agent.store import ops as journal
    key=sys.argv[1]
    with Store() as db:
        data=journal.load_task(db,key)
    task=Path(data['task'])
    # The task is generated exclusively from structured diagnostics, never HR text.
    command=data['command']+[(task/'task.md').read_text()]
    env={k:v for k,v in os.environ.items() if k in {'HOME','PATH','LANG','LC_ALL','JOB_AGENT_HOME','PYTHONPATH','TMPDIR'}}
    started=time.time()
    result={'started_at':started,'exit_code':None}
    try:
        with (task/'fixer.log').open('ab') as log:
            child=subprocess.Popen(command,cwd=data['repo'],env=env,stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
            result['pid']=child.pid
            try:
                result['exit_code']=child.wait(timeout=data['timeout'])
            except subprocess.TimeoutExpired:
                import signal
                os.killpg(child.pid,signal.SIGTERM)
                try: child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid,signal.SIGKILL); child.wait()
                result['error']='timeout'
            log.write((json.dumps({k:result[k] for k in ('started_at','exit_code','error') if k in result})+'\n').encode())
    except Exception as error:
        result['error']=type(error).__name__
    result['finished_at']=time.time()
    with Store() as db:
        journal.save_result(db,key,result)


if __name__=='__main__': main()
