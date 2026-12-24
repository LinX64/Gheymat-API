#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import math
import os
import random
import sys
import traceback
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from statistics import fmean

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_ranges as lr
import next_day_range as nd

sys.path.insert(0, str(nd.ROOT / "tools"))
import gheymat_snapshot
import headline_log

fc, TEHRAN, DAY = nd.fc, lr.TEHRAN, lr.DAY
SLOPE = 0.5
SIGNAL = "usdt"
SAVED_CODES = (SIGNAL, *fc.COINS, "gram", "usd")
CLOSE, CUTOFF = time(20, 30), time(9, 0)
RUN_UNTIL, STORED_BY = time(17, 0), time(17, 10)
MAX_AGE = timedelta(hours=3)
MAX_MOVE = 0.25
FIRST_DAY = date(2026, 12, 26)
LOOKS = (24, 48)
DRAWS, DRAW_SEED = 10_000, 20261226
INFO = b"next-day-prices"
ARTIFACT = "next-day-prices"
OUT = Path(".live-out")


def at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, TEHRAN)


def allowed(now: datetime) -> bool:
    local = now.astimezone(TEHRAN)
    return local.weekday() != fc.FRIDAY and CUTOFF <= local.time() < RUN_UNTIL


def source_points(rows: list) -> dict:
    out = {}
    for row in rows:
        code = row.get("ab") if isinstance(row, dict) else None
        if code in SAVED_CODES:
            out[code] = sorted([stamp, point.get("sp"), point.get("bp")] for point in row.get("ps") or []
                               if (stamp := gheymat_snapshot.normalize_ts(point.get("ts"))))
    return out


def moment(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def signal_points(published: dict, found: dict) -> dict:
    out = {}
    for point in published.get("points", []):
        price = next((point[k] for k in ("sell", "buy", "price") if point.get(k)), None)
        if price:
            out[moment(point["ts"])] = {"stamp": point["ts"], "price": float(price), "from": "published"}
    for stamp, sell, buy in found.get(SIGNAL, []):
        if sell or buy:
            out[moment(stamp)] = {"stamp": stamp, "price": float(sell or buy), "from": "source"}
    return out


def nearest(points: dict, target: datetime, limit: datetime) -> dict | None:
    gap, best = min(((abs(m - target), m) for m in points if m <= limit), default=(MAX_AGE * 2, None))
    if gap > MAX_AGE:
        return None
    return {**points[best], "minutesOff": (best - target).total_seconds() / 60}


def last_change(prices: dict, opened: date, day: date) -> date | None:
    if opened not in prices:
        return None
    last = later = opened
    while (later := later + DAY) < day:
        if prices.get(later, prices[last]) != prices[last]:
            last = later
    return last


def coin_forecasts(closes: dict, opened: date, day: date, points: dict) -> dict:
    cutoff, out = at(day, CUTOFF), {}
    end = nearest(points, cutoff, cutoff)
    for code in fc.COINS:
        last = last_change(closes.get(code, {}), opened, day)
        start = nearest(points, at(last, CLOSE), cutoff) if last else None
        if start is None or end is None:
            continue
        moved, basis = math.log(end["price"] / start["price"]), closes[code][last]
        if abs(moved) <= MAX_MOVE:
            out[code] = {"last": last.isoformat(), "noChange": basis, "start": start, "end": end, "moved": moved,
                         "forecast": basis * math.exp(SLOPE * moved)}
    return out


def forecast(codes: dict, evenings: dict, published: dict, found: dict, now: datetime) -> dict:
    day = now.astimezone(TEHRAN).date()
    coins = {c: codes[c] for c in fc.COINS}
    closes = lr.closes_until(lr.with_evenings(coins, evenings), day - DAY)
    opened = nd.open_days(closes)[-1]
    return {"day": day.isoformat(), "basis": opened.isoformat(), "made": now.isoformat(), "slope": SLOPE,
            "codes": coin_forecasts(closes, opened, day, signal_points(published, found)), "points": found}


def day_errors(doc: dict, closes: dict) -> tuple[float, float] | None:
    day, errors = date.fromisoformat(doc["day"]), []
    for code, made in doc["codes"].items():
        actual = closes[code].get(day)
        if actual and abs(math.log(actual / made["noChange"])) <= MAX_MOVE:
            errors.append((abs(math.log(actual / made["noChange"])), abs(math.log(actual / made["forecast"]))))
    return tuple(fmean(side) for side in zip(*errors)) if errors else None


def sort_days(record: list[dict], codes: dict) -> dict:
    closes = lr.closes_until({c: codes[c] for c in fc.COINS}, date.max)
    days = nd.open_days(closes)
    newest = max(max(prices) for prices in closes.values())
    out: dict = {"scored": {}, "waiting": [], "closed": [], "late": [], "noSignal": [], "wrongBasis": []}
    for doc in sorted(lr.first_of_each_day(record, "day"), key=lambda d: d["day"]):
        day = date.fromisoformat(doc["day"])
        if day > newest:
            out["waiting"].append(doc["day"])
        elif day not in days:
            out["closed"].append(doc["day"])
        elif lr.stored_at(doc) > at(day, STORED_BY):
            out["late"].append(doc["day"])
        elif doc["basis"] != max(d for d in days if d < day).isoformat():
            out["wrongBasis"].append(doc["day"])
        elif (errors := day_errors(doc, closes)) is None:
            out["noSignal"].append(doc["day"])
        else:
            out["scored"][doc["day"]] = errors
    expected = {d.isoformat() for d in days if d >= FIRST_DAY}
    out["missed"] = sorted(expected - set(out["scored"]))
    return out


def look(errors: list[tuple[float, float]]) -> dict:
    flat, made = (sum(side) for side in zip(*errors))
    rng, draws = random.Random(DRAW_SEED), []
    for _ in range(DRAWS):
        picked = rng.choices(errors, k=len(errors))
        base = sum(a for a, _ in picked)
        if base:
            draws.append(1 - sum(b for _, b in picked) / base)
    draws.sort()
    return {"days": len(errors), "gain": 1 - made / flat if flat else None,
            "interval95": [fc.quantile(draws, 0.025), fc.quantile(draws, 0.975)] if draws else None,
            "daysBetter": sum(b < a for a, b in errors)}


def score(record: list[dict], codes: dict, problems: list[dict]) -> dict:
    found = sort_days(record, codes)
    errors = [found["scored"][day] for day in sorted(found["scored"])]
    return {**{name: len(days) if name == "scored" else days for name, days in found.items()}, "problems": problems,
            "files": [{k: doc[k] for k in ("day", "stored", "sha256")} for doc in lr.first_of_each_day(record, "day")],
            "looks": {str(n): look(errors[:n]) for n in LOOKS if len(errors) >= n}}


def read_inputs(hub) -> tuple[dict, dict, dict]:
    read = lr.published(hub)
    codes = read("v1/daily.json")["codes"]
    archived = date.fromisoformat(max(max(series) for series in codes.values() if series))
    evenings = {code: lr.evening_prices(read(f"v1/intraday/{code}"), archived) for code in fc.COINS}
    return codes, evenings, read(f"v1/intraday/{SIGNAL}") or {}


def evenings_covered(published: dict, now: datetime) -> int:
    points = signal_points(published, {})
    days = [now.astimezone(TEHRAN).date() - DAY * n for n in range(1, 7)]
    return sum(nearest(points, at(day, CLOSE), now) is not None for day in days)


def live(env, log, now: datetime, checked: bool, fetch=gheymat_snapshot.fetch_hansha) -> int:
    hub, key = lr.GitHub(env), headline_log.state_keys(env, INFO)
    codes, evenings, published = read_inputs(hub)
    record, problems, broken = lr.earlier_record(hub, key, now, ARTIFACT, at(FIRST_DAY + DAY, CUTOFF))
    log(f"prices: earlier record {'has a new problem' if broken else 'has an old problem' if problems else 'ok'}")
    today = now.astimezone(TEHRAN).date().isoformat()
    if not checked:
        made = forecast(codes, evenings, published, source_points(fetch(requests.Session())), now)
        docs, _ = lr.unpacked(lr.packed(made, record, problems, key, "day"), now.isoformat(), key)
        score(docs, codes, problems)
        log(f"prices: rehearsal done, coins {len(made['codes'])}, point lists {len(made['points'])}, "
            f"evenings {evenings_covered(published, now)} of 6")
        return 0
    if any(doc["day"] == today for doc in record):
        log("prices: today is sealed already")
    elif not allowed(now) or now.astimezone(TEHRAN).date() < FIRST_DAY:
        log("prices: nothing to seal now")
    else:
        made = forecast(codes, evenings, published, source_points(fetch(requests.Session())), now)
        raw = lr.packed(made, record, problems, key, "day")
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "prices.bin").write_bytes(raw)
        log(f"prices: sealed sha256 {hashlib.sha256(raw).hexdigest()}")
        log(f"prices: coins with a forecast {len(made['codes'])} of {len(fc.COINS)}")
    body = score(record, codes, problems)
    nd.seal(body, env, OUT / "score")
    log(f"prices: scored days {body['scored']}, missed days {len(body['missed'])}, waiting {len(body['waiting'])}")
    return 1 if broken else 0


def main(argv=None, env=None, log=print) -> int:
    command = (sys.argv[1:] if argv is None else argv)[0]
    env = os.environ if env is None else env
    try:
        return live(env, log, datetime.now(timezone.utc), checked=command == "seal")
    except (Exception, SystemExit) as e:
        log(f"prices: failed ({type(e).__name__})")
        nd.seal({"failed": traceback.format_exc()}, env, OUT / "score")
        return 1


if __name__ == "__main__":
    sys.exit(main())
