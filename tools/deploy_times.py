import json
import math
from pathlib import Path

import cadence

FILE_NAME = "deploy-times.json"
DAY_SECONDS = 86400
KEEP_SECONDS = 40 * DAY_SECONDS
REPORT_SECONDS = 30 * DAY_SECONDS
LIMIT_SECONDS = 600


def _stamp(value, now):
    return type(value) is int and 0 < value <= now


def load(text, now):
    try:
        found = json.loads(text)
        since, deploys = found["since"], found["deploys"]
        if _stamp(since, now):
            return since, sorted(moment for moment in deploys if _stamp(moment, now))
    except (ValueError, TypeError, KeyError, RecursionError):
        pass
    return None, []


def added(text, now):
    since, deploys = load(text, now)
    cutoff = now - KEEP_SECONDS
    since = now if since is None else max(since, cutoff)
    return json.dumps({"since": since, "deploys": [*(t for t in deploys if t >= cutoff), now]})


def open_days(now):
    offset = cadence.TEHRAN_OFFSET.total_seconds()
    start = now - REPORT_SECONDS
    closed = start - (start + offset) % DAY_SECONDS
    while True:
        opened = closed = cadence.next_day_open(closed)
        while cadence.in_day_window(closed):
            closed += 3600
        if closed > now:
            return
        yield opened, closed


def summary(text, now):
    since, deploys = load(text, now)
    days = {}
    if since is None:
        return days
    for opened, closed in open_days(now):
        if opened < since:
            continue
        inside = [moment for moment in deploys if opened <= moment <= closed]
        marks = [opened, *inside, closed]
        gaps = [int(later - earlier) for earlier, later in zip(marks, marks[1:])]
        days[cadence.local_time(opened).date().isoformat()] = {
            "deploys": len(inside),
            "longestGapSeconds": max(gaps),
            "gapsOverLimit": sum(gap > LIMIT_SECONDS for gap in gaps),
        }
    return days


def line(days):
    worst = math.ceil(max(day["longestGapSeconds"] for day in days.values()) / 60) if days else "none"
    return f"report: deploys open_days={len(days)} worst_gap_minutes={worst}"


def report(feed_dir, now, log):
    try:
        try:
            text = (Path(feed_dir) / FILE_NAME).read_text(encoding="utf-8")
        except (OSError, ValueError):
            text = ""
        days = summary(text, now)
        log(line(days))
        return days
    except Exception as e:
        log(f"report: deploys failed ({type(e).__name__})")
        return {}
