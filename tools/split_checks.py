import json
import math
import re
from datetime import date, timedelta
from pathlib import Path

import cadence

FILE_NAME = "publish-checks.json"
FLAG = "GHEYMAT_SPLIT_CHECK"
KEEP_DAYS = 35
REPORT_DAYS = 30
DAY_SECONDS = 86400
FOUND = re.compile(r"^split check: compared=([01]) open=([01])$", re.MULTILINE)


def output_line(compared, open_split):
    return f"split check: compared={int(compared)} open={int(open_split)}"


def found(output):
    match = FOUND.search(output)
    return (match[1] == "1", match[2] == "1") if match else None


def _counts(value):
    if type(value) is not list or len(value) != 3 or any(type(n) is not int or n < 0 for n in value):
        return False
    publishes, compared, open_splits = value
    return publishes > 0 and compared <= publishes and open_splits <= publishes


def _day(text, today, span):
    try:
        return today - timedelta(days=span) < date.fromisoformat(text) <= today
    except ValueError:
        return False


def load(text, now, span):
    today = cadence.local_time(now).date()
    try:
        entries = sorted(json.loads(text).items())
    except (ValueError, AttributeError, RecursionError):
        return {}
    return {day: counts for day, counts in entries if _day(day, today, span) and _counts(counts)}


def added(text, now, compared, open_split):
    days = load(text, now, KEEP_DAYS)
    today = cadence.local_time(now).date().isoformat()
    before = days.get(today, [0, 0, 0])
    days[today] = [before[0] + 1, before[1] + int(compared), before[2] + int(open_split)]
    return json.dumps(days)


def summary(text, now):
    return {day: dict(zip(("publishes", "compared", "open"), counts))
            for day, counts in load(text, now - DAY_SECONDS, REPORT_DAYS).items()}


def line(days):
    publishes, compared, open_splits = (sum(day[name] for day in days.values())
                                        for name in ("publishes", "compared", "open"))
    clean = f"{math.floor(1000 * (publishes - open_splits) / publishes) / 10:.1f}" if publishes else "none"
    return f"report: agreement days={len(days)} publishes={publishes} compared={compared} clean_percent={clean}"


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
        log(f"report: agreement failed ({type(e).__name__})")
        return {}
