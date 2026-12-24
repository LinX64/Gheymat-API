from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

import day_record
import gheymat_ai
import gheymat_forecast as fc
from times import TEHRAN, iso

LOGICAL = "v1/ai/next-day"
METHOD = "next-day-range-v1"
SETTLED = time(23, 25)
DAY = timedelta(days=1)


def finished_day(now: datetime) -> date:
    moment = now.astimezone(TEHRAN)
    return moment.date() if moment.time() >= SETTLED else moment.date() - DAY


def has_close(doc: dict, code: str, day: date) -> bool:
    metal = code in day_record.METALS
    first, last = (day_record.METAL_COMPLETE, day_record.METAL_CLOSE) if metal else (day_record.COMPLETE, time.max)
    return any(first <= day_record.local(point["ts"]).time() <= last for point in day_record.day_points(doc, day))


def coin_moved(daily: dict, doc: dict, code: str, day: date) -> bool:
    closes = dict(fc.clean_series(gheymat_ai.points_from_series(daily["codes"].get(code, {}))))
    if day not in closes:
        if not has_close(doc, code, day - DAY):
            return False
        closes = {d: price for d, (price, _) in day_record.own_closes(doc, code, day).items()}
    earlier = [d for d in closes if d < day]
    return day in closes and bool(earlier) and closes[day] != closes[max(earlier)]


def made(daily: dict, docs: dict, day: date) -> dict:
    ready = {code: doc if has_close(doc, code, day) else {} for code, doc in docs.items()}
    opened = any(coin_moved(daily, ready.get(code, {}), code, day) for code in fc.COINS)
    if not opened or (day + DAY).weekday() == fc.FRIDAY:
        return {}
    history = {code: day_record.used_history(code, daily, doc, day) for code, doc in ready.items()}
    return {code: found for code, found in day_record.ranges(history).items() if found["basisDay"] == day.isoformat()}


def in_prices(found: dict) -> dict:
    low, high = (fc.price_digits(found["basis"] * math.exp(edge)) for edge in found["bands"]["follows"])
    return {"basis": found["basis"], "low": low, "high": high}


def publish(daily: dict, write_doc, load_doc, now: datetime, log) -> None:
    day = finished_day(now)
    docs = {code: load_doc(f"v1/intraday/{code}") or {} for code in daily["codes"]}
    ranges = {code: in_prices(found) for code, found in made(daily, docs, day).items()}
    old = load_doc(LOGICAL) or {}
    if ranges and old.get("basisDate") == day.isoformat():
        ranges |= old["ranges"]
    doc = {"generatedAt": iso(now), "basisDate": day.isoformat(), "target": (day + DAY).isoformat(), "band": fc.BAND,
           "method": METHOD, "ranges": ranges}
    write_doc(LOGICAL, old if {**doc, "generatedAt": old.get("generatedAt")} == old else doc)
    log(f"ai: next-day ranges {len(ranges)}")
