"""UTC timestamps shared by storage modules."""
from datetime import datetime, timezone


def now():
    return datetime.now(timezone.utc).isoformat()
