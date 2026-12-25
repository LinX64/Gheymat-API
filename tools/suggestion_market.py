from __future__ import annotations

import math
from statistics import median

import crypto_history
import endpoints
from suggestion_score import DAY, HOUR, RULES, whole_hour

LIMITS = RULES["sources"]
COMPARED = (None, "gaps", "days late")
DIGITS = 6
NAMES = {"btc": "Bitcoin", "eth": "Ethereum", "sol": "Solana", "xrp": "XRP"}


def decimals(price: float) -> int:
    return min(max(DIGITS - 1 - math.floor(math.log10(price)), 0), 10)


def candle(values) -> tuple | None:
    opened, high, low, close, volume = map(float, values)
    good = all(map(math.isfinite, (opened, high, low, close, volume))) and volume >= 0
    return (opened, high, low, close, volume) if good and 0 < low <= min(opened, close) <= max(opened, close) <= high else None


def rows_to_candles(rows, columns: tuple, seconds: int, now: float) -> dict:
    out = {}
    for row in rows:
        t, found = int(row[0]), candle(row[c] for c in columns)
        if found and t % seconds == 0 and t + seconds <= now:
            out[t] = found
    return out


def parse_first(payload, seconds: int, now: float) -> dict:
    try:
        if payload.get("error"):
            return {}
        rows = next(v for k, v in payload["result"].items() if k != "last")
        return rows_to_candles(rows, (1, 2, 3, 4, 6), seconds, now)
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError, IndexError, OverflowError):
        return {}


def parse_second(payload, seconds: int, now: float) -> dict:
    try:
        if payload["code"] != "200000":
            return {}
        return rows_to_candles(payload["data"], (1, 3, 4, 2, 5), seconds, now)
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, OverflowError):
        return {}


def crypto_source(session, code: str, now: float) -> dict:
    pair = crypto_history.PAIRS[code]
    first = {s: parse_first(crypto_history._get(session, endpoints.CANDLES_FIRST, {"pair": pair, "interval": s // 60}), s, now)
             for s in (HOUR, DAY)}
    ask = {"type": "1hour", "symbol": f"{code.upper()}-USDT", "startAt": int(now) - 2 * DAY, "endAt": int(now)}
    second = parse_second(crypto_history._get(session, endpoints.CANDLES_DEEP, ask), HOUR, now)
    return {"hours": first[HOUR], "days": first[DAY], "second": second}


SOURCES = dict.fromkeys(RULES["markets"], crypto_source)


def holes(candles: dict, step: int, count: int) -> bool:
    last = max(candles, default=0)
    return any(last - i * step not in candles for i in range(count))


def problem(found: dict, now: float) -> str | None:
    hours, second = found["hours"], found["second"]
    end = whole_hour(now)
    if not hours or not second:
        return "missing"
    if now - (max(hours) + HOUR) > LIMITS["max_age_minutes"] * 60:
        return "late"
    last = max(hours)
    common = [last - i * HOUR for i in range(LIMITS["compare_hours"])]
    if any(t not in second for t in common):
        return "late"
    apart = [abs(hours[t][3] / second[t][3] - 1) for t in common]
    if median(apart) > LIMITS["median_gap"] or apart[0] > LIMITS["last_gap"]:
        return "disagree"
    if holes(found["days"], DAY, LIMITS["whole_days"]) or holes(hours, HOUR, LIMITS["whole_hours"]):
        return "gaps"
    return "days late" if max(found["days"]) + DAY < end // DAY * DAY else None


def grouped(hours: dict, size: int) -> dict:
    out = {}
    for start in sorted({t // size * size for t in hours}):
        part = [hours.get(start + i * HOUR) for i in range(size // HOUR)]
        if None not in part:
            out[start] = (part[0][0], max(c[1] for c in part), min(c[2] for c in part), part[-1][3], sum(c[4] for c in part))
    return out


def newest(candles: dict, count: int) -> dict:
    return {t: candles[t] for t in sorted(candles)[-count:]}


def frames(found: dict) -> dict:
    return {"1h": found["hours"], "4h": grouped(found["hours"], 4 * HOUR), "1d": found["days"]}
