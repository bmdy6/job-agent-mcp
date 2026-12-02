#!/usr/bin/env python3
"""Preview or transactionally reconcile runtime metadata; never send anything."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3


CONFIRMED = "status='unverified' AND reason_code IN ('application_confirmed_greeting_unknown','application_confirmed_attachment_unknown')"


def counts(db):
    return {
        'monitor_running': db.execute("SELECT count(*) FROM runs WHERE kind='monitor' AND status='running'").fetchone()[0],
        'monitor_superseded': db.execute("SELECT count(*) FROM runs WHERE kind='monitor' AND status='superseded'").fetchone()[0],
        'delivery_reconcilable': db.execute('SELECT count(*) FROM delivery_queue WHERE ' + CONFIRMED).fetchone()[0],
        'delivery_sent': db.execute("SELECT count(*) FROM delivery_queue WHERE status='sent'").fetchone()[0],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path(os.environ.get('JOB_AGENT_HOME', '~/.job-agent')).expanduser() / 'jobs.sqlite3')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='read-only preview (default)')
    mode.add_argument('--apply', action='store_true', help='commit changes atomically')
    args = parser.parse_args()
    # URI modes refuse missing databases; dry-run cannot create files or journals.
    uri = args.db.expanduser().resolve().as_uri() + ('?mode=rw' if args.apply else '?mode=ro')
    with closing(sqlite3.connect(uri, uri=True)) as db:
        try:
            db.execute('BEGIN IMMEDIATE' if args.apply else 'BEGIN')
            before = counts(db)
            changes = {'monitor_superseded': max(0, before['monitor_running'] - 1),
                       'delivery_sent': before['delivery_reconcilable']}
            if args.apply:
                stamp = datetime.now(timezone.utc).isoformat()
                # Most recently updated lifecycle wins; stable tie breakers make
                # repeated execution deterministic. Preserve orphan history.
                db.execute("""UPDATE runs SET status='superseded', finished_at=?, updated_at=?,
                    summary=json_set(summary,'$.state','superseded','$.status','superseded','$.finished_at',?)
                    WHERE kind='monitor' AND status='running' AND run_id <>
                    (SELECT run_id FROM runs WHERE kind='monitor' AND status='running'
                     ORDER BY updated_at DESC, started_at DESC, run_id DESC LIMIT 1)""", (stamp, stamp, stamp))
                db.execute("UPDATE delivery_queue SET status='sent' WHERE " + CONFIRMED)
                after = counts(db)
                db.commit()
            else:
                after = {**before, 'monitor_running': min(1, before['monitor_running']),
                         'monitor_superseded': before['monitor_superseded'] + changes['monitor_superseded'],
                         'delivery_reconcilable': 0,
                         'delivery_sent': before['delivery_sent'] + changes['delivery_sent']}
                db.rollback()
        except Exception:
            db.rollback()
            raise
    print(json.dumps({'mode': 'apply' if args.apply else 'dry-run', 'before': before,
                      'after': after, 'changes': changes}, sort_keys=True))


if __name__ == '__main__':
    main()
