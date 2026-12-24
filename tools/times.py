from __future__ import annotations

from datetime import datetime, timedelta, timezone

TEHRAN_OFFSET = timedelta(hours=3, minutes=30)
TEHRAN = timezone(TEHRAN_OFFSET)
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(STAMP)


def parsed(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))
