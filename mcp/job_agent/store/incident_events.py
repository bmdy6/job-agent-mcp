"""Privacy-safe incident JSONL projection; runtime files stay store-owned."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path


def export(store,home,at):
    """Rebuild the 30-day JSONL projection atomically; replay cannot duplicate lines."""
    today=datetime.fromtimestamp(at,timezone.utc).date()
    cutoff=(today-timedelta(days=29)).isoformat()
    logs=Path(home)/'logs'; logs.mkdir(parents=True,exist_ok=True,mode=0o700)
    groups={today.isoformat():[]}
    for row in store.connection.execute("SELECT summary FROM events WHERE source_key LIKE 'incident:%' AND occurred_at>=? ORDER BY id",(cutoff,)):
        event=json.loads(row[0]); day=event['time'][:10]
        if cutoff<=day<=today.isoformat(): groups.setdefault(day,[]).append(event)
    for day,events in groups.items():
        target=logs/('incidents.jsonl' if day==today.isoformat() else 'incidents.'+day+'.jsonl')
        tmp=target.with_suffix('.tmp')
        fd=os.open(tmp,os.O_CREAT|os.O_TRUNC|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as stream:
            for event in events: stream.write(json.dumps(event,ensure_ascii=False)+'\n')
        os.replace(tmp,target)
    for path in logs.glob('incidents.????-??-??.jsonl'):
        if path.name[10:20]<cutoff: path.unlink()
