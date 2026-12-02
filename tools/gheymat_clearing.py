from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

LOGICAL = "v1/ai/clearing"
SOURCE = Path(__file__).resolve().parent / "clearing_schedule.json"
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
WEEKDAYS = ("sat", "sun", "mon", "tue", "wed", "thu", "fri")
HOLIDAY_HORIZON_DAYS = 60


def _times(value, name: str) -> list[str]:
    if not isinstance(value, list) or not value or any(not isinstance(t, str) or not TIME.match(t) for t in value):
        raise ValueError(f"{name}: bad time list")
    if value != sorted(set(value)):
        raise ValueError(f"{name}: times must be sorted and unique")
    return list(value)


def _rule(value, name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name}: missing")
    cutoff = value.get("satnaCutoff")
    if not isinstance(cutoff, str) or not TIME.match(cutoff):
        raise ValueError(f"{name}: bad satnaCutoff")
    return {"paya": _times(value.get("paya"), f"{name}.paya"), "satnaCutoff": cutoff}


def _weekdays(value, name: str) -> list[str]:
    if not isinstance(value, list) or any(d not in WEEKDAYS for d in value) or len(set(value)) != len(value):
        raise ValueError(f"{name}: bad weekday list")
    return list(value)


def _holidays(value) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("holidays: not a list")
    out = [date.fromisoformat(d).isoformat() if isinstance(d, str) else _bad() for d in value]
    if out != sorted(set(out)):
        raise ValueError("holidays: must be sorted and unique")
    return out


def _bad():
    raise ValueError("holidays: not a date string")


def build(source: dict) -> dict:
    if not isinstance(source, dict) or source.get("version") != 1 or source.get("tz") != "Asia/Tehran":
        raise ValueError("clearing: bad version or tz")
    checked = date.fromisoformat(source["checkedAt"])
    return {
        "version": 1,
        "generatedAt": f"{checked.isoformat()}T00:00:00Z",
        "tz": "Asia/Tehran",
        "normal": _rule(source.get("normal"), "normal"),
        "short": _rule(source.get("short"), "short"),
        "shortWeekdays": _weekdays(source.get("shortWeekdays"), "shortWeekdays"),
        "closedWeekdays": _weekdays(source.get("closedWeekdays"), "closedWeekdays"),
        "holidays": _holidays(source.get("holidays")),
    }


def holidays_cover(doc: dict, now: datetime) -> bool:
    horizon = (now.astimezone(timezone.utc).date() + timedelta(days=HOLIDAY_HORIZON_DAYS)).isoformat()
    return bool(doc["holidays"]) and doc["holidays"][-1] >= horizon


def publish(write_doc, now: datetime | None = None, log=print, path: Path = SOURCE) -> dict | None:
    try:
        doc = build(json.loads(path.read_text(encoding="utf-8")))
        write_doc(LOGICAL, doc)
        if not holidays_cover(doc, now or datetime.now(timezone.utc)):
            log("ai: clearing holidays list ends within 60 days")
        return doc
    except Exception as e:
        log(f"ai: clearing skipped: {type(e).__name__}")
        return None
