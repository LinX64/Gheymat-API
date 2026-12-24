from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

import day_record
import gheymat_forecast as fc
from times import TEHRAN, iso

LOGICAL = "v1/ai/next-day"
METHOD = "next-day-range-v1"
SETTLED = time(23, 25)
DAY = timedelta(days=1)


def finished_day(now: datetime) -> date:
    moment = now.astimezone(TEHRAN)
    return moment.date() if moment.time() >= SETTLED else moment.date() - DAY


def settled(daily: dict, docs: dict, day: date) -> bool:
    return any(day.isoformat() in series for series in daily["codes"].values()) or any(
        day_record.local(point["ts"]).time() >= SETTLED
        for doc in docs.values() for point in day_record.day_points(doc, day))


def in_prices(made: dict) -> dict:
    low, high = (fc.price_digits(made["basis"] * math.exp(edge)) for edge in made["bands"]["follows"])
    return {"basis": made["basis"], "low": low, "high": high}


def ranges(daily: dict, docs: dict, day: date) -> dict:
    if (day + DAY).weekday() == fc.FRIDAY or not settled(daily, docs, day):
        return {}
    history = {code: day_record.used_history(code, daily, doc, day) for code, doc in docs.items()}
    return {code: in_prices(made) for code, made in day_record.ranges(history).items()
            if made["basisDay"] == day.isoformat()}


def publish(daily: dict, write_doc, load_doc, now: datetime, log) -> None:
    day = finished_day(now)
    doc = load_doc(LOGICAL)
    if not doc or doc["basisDate"] != day.isoformat() or not doc["ranges"]:
        docs = {code: load_doc(f"v1/intraday/{code}") or {} for code in daily["codes"]}
        doc = {"generatedAt": iso(now), "basisDate": day.isoformat(), "band": fc.BAND, "method": METHOD,
               "ranges": ranges(daily, docs, day)}
    write_doc(LOGICAL, doc)
    log(f"ai: next-day ranges {len(doc['ranges'])}")
