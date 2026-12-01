"""Explicit, outbound-only repair. Preview on a snapshot; --confirm writes locally.

No notification sender, delivery adapter, cursor reset, or recruiter action.
"""
import argparse
import os
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
from datetime import datetime, timezone
from job_agent.config import load_config, job_agent_home
from job_agent.store import Store
from job_agent.ops.replies import pending
from job_agent.monitor.repository import ingest
from job_agent.browser.platform_lock import platform_lock
from job_agent.browser.ego import EgoBrowser
from job_agent.platforms.boss.replies import ReplySource


def repair(store, events):
    # Keep only positive user activity; no attachment names or free-text history.
    outbound=[replace(e, body=e.body if e.body.startswith('[已发送') else '[已发送文字回复]')
              for e in events if e.direction == 'outgoing']
    return ingest(store, 'boss', outbound)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--confirm', action='store_true')
    args=parser.parse_args()
    cfg=load_config()
    path=job_agent_home()/'jobs.sqlite3'
    with platform_lock('boss', existing_only=True), tempfile.TemporaryDirectory() as scratch:
        snapshot=Path(scratch)/'snapshot.sqlite3'
        with sqlite3.connect(path.as_uri()+'?mode=ro', uri=True) as source, sqlite3.connect(snapshot) as target:
            source.backup(target)
        with Store(snapshot) as store:
            before=pending(store,cfg,include_draft=False)
            jobs={r['job_id'] for r in before if r['platform']=='boss'}
            ids={r['message_id'].split(':')[0] for r in store.list_replies() if r['job_id'] in jobs and r['id_origin']=='platform'}
            class Cursor:
                baseline=False
                selected=0
                def select(self, summary):
                    wanted=summary.conversation_id in ids
                    self.selected+=int(wanted)
                    return wanted
                def acknowledge(self, summary):
                    pass
            cursor=Cursor()
            browser=EgoBrowser(human_input=cfg.browser.human_input,keepalive_seconds=0)
            events=ReplySource().fetch(browser.space(cfg.engine.monitor.task_space_name),cursor=cursor)
            added=repair(store,events)
            after=pending(store,cfg,include_draft=False)
            print(dict(preview=not args.confirm, selected=cursor.selected, added=added,
                       pending_before=len(before), pending_after=len(after)))
        if args.confirm:
            backup=path.with_name('jobs.before-outbound-backfill-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'.sqlite3')
            fd=os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as source, sqlite3.connect(backup) as target:
                source.backup(target)
            backup.chmod(0o600)
            with Store(path) as store:
                print(dict(added=repair(store,events), pending_after=len(pending(store,cfg,include_draft=False))))


if __name__ == '__main__':
    main()
