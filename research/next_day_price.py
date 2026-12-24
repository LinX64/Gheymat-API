#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import sys
import time
import traceback
from bisect import bisect_left, bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import StatisticsError, correlation, fmean, median

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import closed_hours as ch
import saved_record

fc = ch.fc
SIGNAL, GRAM, DOLLAR = "usdt", ch.GRAM, "usd"
FEED_CODES = (*fc.COINS, GRAM, DOLLAR, SIGNAL)
START = datetime(2022, 12, 1, tzinfo=timezone.utc)
FIRST_DAY = date(2022, 12, 1)
HELD_OUT_FROM = date(2025, 12, 27)
CLOSE = ch.COIN_CLOSE
DAILY_TIME = (23, 30)
EARLIEST, LATEST = (3, 30), (11, 0)
MIN_CHANGE_DAYS = 100
CHANGE_TAIL = 0.05
MAX_STEP = 90 * 60
MAX_AGE = 3 * ch.HOUR
MAX_MOVE = ch.MAX_MOVE
BURN_IN = 60
SHRINK = 60
DAILY_GAP, DAILY_SHARE, DAILY_CORRELATION = 0.015, 0.90, 0.80
YEAR_SHARE, YEAR_DAYS = 0.85, 100
NIGHT_GAP, NIGHT_SHARE, NIGHT_CORRELATION = 0.010, 0.85, 0.70
MAX_FLAT, MAX_MISSING, MIN_SAME_CLOSE = 0.20, 0.10, 0.90
MIN_HELD_OUT, MIN_EARLIER = 120, 500
DRAWS = 10_000
STRICT, USUAL = 0.992, 0.95
RANGE_ERRORS, RANGE_SHARE = 250, 0.80
PAGE = 500
PAUSE = 2.05
MAX_READ_SECONDS = 215
HEADERS = {"User-Agent": "study-client/1.0", "Accept": "application/json"}
DAY = timedelta(days=1)


class Refused(Exception):
    pass


class Points:
    def __init__(self, pairs):
        rows = sorted(dict(pairs).items())
        self.times = [moment for moment, _ in rows]
        self.prices = [price for _, price in rows]

    def price(self, moment: float) -> float | None:
        i = bisect_right(self.times, moment) - 1
        return self.prices[i] if i >= 0 and moment - self.times[i] <= MAX_AGE else None

    def nearest(self, moment: float) -> float | None:
        i = bisect_right(self.times, moment)
        close = [(abs(self.times[j] - moment), j) for j in (i - 1, i) if 0 <= j < len(self.times)]
        gap, j = min(close, default=(math.inf, 0))
        return self.prices[j] if gap <= MAX_AGE else None

    def move(self, start: float, end: float) -> float | None:
        first, last = self.price(start), self.price(end)
        return math.log(last / first) if first and last else None


def finished(candles) -> Points:
    return Points((start + ch.HOUR, price) for start, price in candles)


class Slope:
    def __init__(self, pairs: list[dict]):
        by_day: dict = {}
        for pair in pairs:
            by_day.setdefault(pair["day"], []).append(pair)
        self.days, self.values = sorted(by_day), []
        both = own = 0.0
        for n, day in enumerate(self.days, 1):
            both += sum(p["world"] * p["local"] for p in by_day[day])
            own += sum(p["world"] ** 2 for p in by_day[day])
            self.values.append(max(0.0, both / own * n / (n + SHRINK)) if own else 0.0)

    def before(self, day: date) -> float | None:
        i = bisect_left(self.days, day)
        return self.values[i - 1] if i >= BURN_IN else None


def first_change(recorded: dict, day: date) -> float | None:
    changes = []
    for by_day in recorded.values():
        before, now = by_day.get(day - DAY), by_day.get(day)
        if not before or not now:
            continue
        walk = [before[-1], *now]
        for (earlier, _), (moment, price) in zip(walk, walk[1:]):
            if price != before[-1][1]:
                changes.append((moment, moment - earlier <= MAX_STEP))
                break
    moment, usable = min(changes, default=(0.0, False))
    return (moment - ch.at(day, (0, 0))) / 60 if usable else None


def settle_time(recorded: dict, sessions: list[date]) -> dict:
    found = [m for day in sessions if (m := first_change(recorded, day)) is not None]
    minutes = EARLIEST[0] * 60 + EARLIEST[1]
    if len(found) >= MIN_CHANGE_DAYS:
        settled = math.floor(fc.quantile(sorted(found), CHANGE_TAIL) / 30) * 30
        minutes = min(max(settled, minutes), LATEST[0] * 60 + LATEST[1])
    recorded_days = sum(any(day in by_day for by_day in recorded.values()) for day in sessions)
    return {"time": divmod(minutes, 60), "days": len(found), "recordedOpenDays": recorded_days,
            "movedBefore": sum(m < minutes for m in found) / len(found) if found else None}


def close_of(pair) -> float | None:
    return pair[1] if pair[1] is not None else pair[0]


def same_close(recorded: dict, codes: dict) -> dict:
    same, late = [], []
    for code, by_day in recorded.items():
        for day, points in by_day.items():
            pair = codes[code].get(day.isoformat())
            if pair is None or not close_of(pair):
                continue
            same.append(abs(points[-1][1] / close_of(pair) - 1) < 1e-9)
            if points[-1][0] >= ch.at(day, CLOSE):
                late.append(same[-1])
    share = fmean(same) if same else 0.0
    return {"share": share, "coinDays": len(same), "shareWithEveningPoint": fmean(late) if late else None,
            "coinDaysWithEveningPoint": len(late), "ok": share >= MIN_SAME_CLOSE}


def agreement(pairs: list[tuple], gap: float) -> dict:
    try:
        linked = correlation([a for a, _ in pairs], [b for _, b in pairs])
    except StatisticsError:
        linked = None
    return {"days": len(pairs), "share": fmean(abs(a - b) <= gap for a, b in pairs) if pairs else 0.0,
            "correlation": linked}


def daily_check(saved: dict, tether: Points) -> tuple[dict, dict]:
    prices, by_year = {date.fromisoformat(d): p for d, p in saved.items()}, {}
    for day in sorted(prices):
        ends = [tether.nearest(ch.at(d, DAILY_TIME)) for d in (day, day + DAY)]
        if day + DAY in prices and None not in ends:
            by_year.setdefault((day + DAY).year, []).append(
                (math.log(prices[day + DAY] / prices[day]), math.log(ends[1] / ends[0])))
    whole = agreement([pair for pairs in by_year.values() for pair in pairs], DAILY_GAP)
    whole["ok"] = whole["share"] >= DAILY_SHARE and (whole["correlation"] or 0) >= DAILY_CORRELATION
    years = {year: agreement(pairs, DAILY_GAP) for year, pairs in by_year.items() if len(pairs) >= YEAR_DAYS}
    return whole, {"years": years, "ok": bool(years) and all(y["share"] >= YEAR_SHARE for y in years.values())}


def candle_checks(record: dict, tether: Points, sessions: list[date], moment: tuple[int, int]) -> dict:
    whole, years = daily_check(record["daily"].get(SIGNAL, {}), tether)
    own, nights, moves = Points(record["points"].get(SIGNAL, {}).items()), [], []
    for last, day in zip(sessions, sessions[1:]):
        if last < FIRST_DAY:
            continue
        window = ch.at(last, CLOSE), ch.at(day, moment)
        moved, saved = tether.move(*window), own.move(*window)
        moves.append(moved)
        if None not in (moved, saved):
            nights.append((saved, moved))
    night = agreement(nights, NIGHT_GAP)
    night["ok"] = night["share"] >= NIGHT_SHARE and (night["correlation"] or 0) >= NIGHT_CORRELATION
    known = [m for m in moves if m is not None]
    flat = fmean(m == 0 for m in known) if known else 1.0
    missing = 1 - len(known) / len(moves) if moves else 1.0
    return {"a": whole, "b": years, "c": night, "d": {"share": flat, "days": len(known), "ok": flat <= MAX_FLAT},
            "e": {"share": missing, "days": len(moves), "ok": missing <= MAX_MISSING}}


def pairs_of(closes: dict, sessions: list[date], signal, moment: tuple[int, int], clock=CLOSE,
             targets: list[date] | None = None) -> list[dict]:
    before = dict(zip(sessions[1:], sessions))
    return [{**pair, "code": code, "reopening": pair["day"] in before and pair["day"] - before[pair["day"]] > DAY}
            for code, prices in closes.items()
            for pair in ch.daily_pairs(prices, sessions, signal, clock, targets, moment)
            if pair["last"] >= FIRST_DAY]


def kept(pairs: list[dict]) -> list[dict]:
    return [p for p in pairs if abs(p["local"]) <= MAX_MOVE and abs(p["world"]) <= MAX_MOVE]


def rows_of(pairs: list[dict]) -> list[dict]:
    used = kept(pairs)
    slope, out = Slope(used), []
    for pair in used:
        b = slope.before(pair["day"])
        if b is not None:
            out.append({**pair, "b": b, "shift": b * pair["world"]})
    return out


def by_day(rows: list[dict]) -> dict:
    out: dict = {}
    for row in rows:
        out.setdefault(row["day"], []).append((abs(row["local"]), abs(row["local"] - row["shift"])))
    return {day: tuple(fmean(column) for column in zip(*out[day])) for day in sorted(out)}


def drawn_gains(days: dict) -> list[float]:
    weeks: dict = {}
    for day, (flat, moved) in days.items():
        slot = weeks.setdefault(ch.week_of(day), [0.0, 0.0])
        slot[0] += flat
        slot[1] += moved
    totals = [(0.0, 0.0)]
    for week in sorted(weeks):
        totals.append((totals[-1][0] + weeks[week][0], totals[-1][1] + weeks[week][1]))
    n, rng, out = len(weeks), random.Random(ch.DRAW_SEED), []
    size = min(ch.BLOCK_WEEKS, n)
    for _ in range(DRAWS):
        flat = moved = 0.0
        left = n
        while left:
            start, take = rng.randrange(n - size + 1), min(size, left)
            flat += totals[start + take][0] - totals[start][0]
            moved += totals[start + take][1] - totals[start][1]
            left -= take
        if flat:
            out.append(1 - moved / flat)
    return sorted(out)


def interval(draws: list[float], level: float) -> list[float]:
    tail = (1 - level) / 2
    return [fc.quantile(draws, tail), fc.quantile(draws, 1 - tail)]


def score(rows: list[dict]) -> dict:
    days = by_day(rows)
    flat, moved = (sum(v[i] for v in days.values()) for i in (0, 1))
    draws = drawn_gains(days) if flat else []
    if not draws:
        return {"days": len(days), "coinDays": len(rows), "gain": None}
    return {"days": len(days), "coinDays": len(rows), "weeks": len({ch.week_of(d) for d in days}),
            "first": min(days).isoformat(), "last": max(days).isoformat(), "gain": 1 - moved / flat,
            "interval95": interval(draws, USUAL), "interval992": interval(draws, STRICT),
            "noChangeError": flat / len(days), "forecastError": moved / len(days),
            "meanB": fmean(r["b"] for r in rows)}


def blocks(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    return [r for r in rows if r["day"] < HELD_OUT_FROM], [r for r in rows if r["day"] >= HELD_OUT_FROM]


def both_blocks(rows: list[dict]) -> dict:
    return {name: score(part) for name, part in zip(("earlier", "heldOut"), blocks(rows))}


def verdict(earlier: dict, held_out: dict, repeated: dict) -> dict:
    legs = {"earlier": earlier["interval992"][0] > 0, "heldOut": held_out["interval95"][0] > 0,
            "repeated": repeated["interval95"][0] > 0}
    if legs["earlier"] and legs["heldOut"]:
        name = "pass" if legs["repeated"] else "fail: not robust"
    else:
        name = "fail"
    return {"legs": legs, "result": name, "passes": all(legs.values())}


def enough(rows: list[dict]) -> bool:
    earlier, held_out = (len({r["day"] for r in part}) for part in blocks(rows))
    return earlier >= MIN_EARLIER and held_out >= MIN_HELD_OUT


def with_gold(rows: list[dict], gold: ch.World, moment: tuple[int, int]) -> dict:
    left: dict = {}
    for row in rows:
        moved = gold.move(ch.at(row["last"], CLOSE), ch.at(row["day"], moment))
        if moved is not None:
            left.setdefault(row["code"], []).append((row, moved))
    added, same = [], []
    for found in left.values():
        betas = ch.Betas([{"day": r["day"], "world": g, "local": r["local"] - r["shift"]} for r, g in found])
        for row, moved in found:
            beta = betas.before(row["day"])
            if beta is not None:
                added.append({**row, "shift": row["shift"] + beta * moved})
                same.append(row)
    return {"withGold": both_blocks(added), "sameDaysWithoutGold": both_blocks(same)}


def own_signal(rows: list[dict], own: Points, moment: tuple[int, int]) -> dict:
    found, candle, moves = [], [], {}
    for row in rows:
        moved = own.move(ch.at(row["last"], CLOSE), ch.at(row["day"], moment))
        if moved is not None:
            found.append({**row, "shift": row["b"] * moved})
            candle.append(row)
            moves[row["day"]] = (moved, row["world"])
    return {"own": score(found), "candlesOnSameDays": score(candle),
            "agreement": agreement(list(moves.values()), NIGHT_GAP)}


def range_reading(rows: list[dict]) -> dict:
    errors, days = {}, {}
    for row in sorted(rows, key=lambda r: r["day"]):
        miss, seen = abs(row["local"] - row["shift"]), errors.setdefault(row["code"], [])
        if len(seen) >= RANGE_ERRORS and row["day"] >= HELD_OUT_FROM:
            width = fc.quantile(sorted(seen[-RANGE_ERRORS:]), RANGE_SHARE)
            days.setdefault(row["day"], []).append(miss <= width)
        seen.append(miss)
    inside = [flag for flags in days.values() for flag in flags]
    return {"days": len(days), "coinDays": len(inside), "inside": sum(inside),
            "daysByCoinsInside": dict(sorted(Counter(sum(flags) for flags in days.values()).items()))}


def readings(data: dict, pairs: list[dict], rows: list[dict], moment: tuple[int, int]) -> dict:
    closes, sessions, tether = data["closes"], data["sessions"], data["tether"]
    coins = {c: closes[c] for c in fc.COINS}
    fixed = [{**r, "b": 1.0, "shift": r["world"]} for r in rows]
    return {"reopening": both_blocks([r for r in rows if r["reopening"]]),
            "ordinary": both_blocks([r for r in rows if not r["reopening"]]),
            "sincePublished": score([r for r in rows if r["day"] >= ch.LIVE_SINCE]),
            "byCoin": {c: both_blocks([r for r in rows if r["code"] == c]) for c in fc.COINS},
            "dollar": both_blocks(rows_of(pairs_of({DOLLAR: closes[DOLLAR]}, data["currencySessions"], tether,
                                                   moment, ch.CURRENCY_CLOSE))),
            "gram": both_blocks(rows_of(pairs_of({GRAM: closes[GRAM]}, sessions, tether, moment))),
            "gold": with_gold(rows, ch.World(data["gold"]), moment),
            "slopeOne": both_blocks(fixed),
            "earliestTime": both_blocks(rows_of(pairs_of(coins, sessions, tether, EARLIEST))),
            "ownSignal": own_signal(rows, data["own"], moment), "range": range_reading(rows),
            "leftOut": {"jumps": sum(abs(p["local"]) > MAX_MOVE for p in pairs),
                        "bigSignals": sum(abs(p["world"]) > MAX_MOVE for p in pairs)}}


def published(points: list) -> dict:
    return {day: found[-1][1] for day, found in ch.by_local_day(points).items()}


def final_closes(prices: dict, seen: dict) -> dict:
    out = {day: price for day, price in prices.items() if day < ch.LIVE_SINCE}
    return out | {day: price for day, price in seen.items() if ch.LIVE_SINCE <= day <= ch.HISTORY_END}


def prepare(feed: dict, record: dict) -> dict:
    codes = feed["codes"]
    closes = {code: dict(rows) for code, rows in ch.usable(codes).items()}
    if not set(fc.COINS) <= set(closes):
        raise RuntimeError("coins")
    saved = {date.fromisoformat(d): p for d, p in record["daily"].get(GRAM, {}).items()}
    recent = {date.fromisoformat(d): close_of(pair) for d, pair in codes.get(GRAM, {}).items() if any(pair)}
    closes[GRAM] = saved | recent
    live = {code: sorted(points) for code, points in feed["live"].items()}
    coin_codes = {c: codes[c] for c in fc.COINS}
    return {"codes": codes, "sessions": ch.session_days(coin_codes), "anyChange": ch.session_days(codes),
            "currencySessions": ch.session_days({c: s for c, s in codes.items() if c not in fc.COINS}),
            "closes": {code: final_closes(prices, published(live.get(code, []))) for code, prices in closes.items()},
            "recorded": {c: ch.by_local_day(list(record["points"].get(c, {}).items())) for c in fc.COINS},
            "own": Points([*record["points"].get(SIGNAL, {}).items(), *live.get(SIGNAL, [])]), "record": record}


def record_checks(data: dict) -> dict:
    missing = {c: sum(d >= ch.LIVE_SINCE and d not in data["closes"][c] for d in data["sessions"]) for c in fc.COINS}
    points = data["record"]["points"].get(SIGNAL, {})
    return {"time": settle_time(data["recorded"], data["sessions"]), "f": same_close(data["recorded"], data["codes"]),
            "openDays": len(data["sessions"]), "unpublishedDays": missing, "signalPoints": len(points),
            "signalDays": len(data["record"]["daily"].get(SIGNAL, {}))}


def decide(data: dict, log, gated: bool = True) -> dict:
    header = record_checks(data)
    sessions, moment = data["sessions"], header["time"]["time"]
    tether = data["tether"] = finished(data["candles"])
    checks = candle_checks(data["record"], tether, sessions, moment) | {"f": header["f"]}
    kept_candles = [row for row in data["candles"] if row[0] < ch.at(ch.HISTORY_END, (24, 0))]
    body = {"header": header, "checks": checks, "candles": len(data["candles"]),
            "candlesHash": hashlib.sha256(json.dumps(kept_candles).encode()).hexdigest()}
    reaches = tether.price(ch.at(sessions[-1], moment)) is not None
    if gated and not (reaches and all(check["ok"] for check in checks.values())):
        return body | {"result": "stopped: data cannot support the test", "reachesLastDay": reaches}
    coins = {c: data["closes"][c] for c in fc.COINS}
    pairs = pairs_of(coins, sessions, tether, moment)
    rows = rows_of(pairs)
    if gated and not enough(rows):
        return body | {"result": "stopped: too few days"}
    log("study: scoring started")
    parts = both_blocks(rows)
    repeated = score(rows_of(pairs_of(coins, sessions, tether, moment, targets=data["anyChange"])))
    body |= {"blocks": parts, "repeatedDays": repeated,
             "verdict": verdict(parts["earlier"], parts["heldOut"], repeated)}
    try:
        body["readings"] = readings(data, pairs, rows, moment)
    except Exception:
        body["readings"] = {"failed": traceback.format_exc()}
        if not gated:
            raise
    return body


def fetch_candles(http, now: float, sleep=time.sleep, clock=time.monotonic) -> list:
    found, start, due = {}, int(START.timestamp()), 0.0
    newest = int(now // ch.HOUR) * ch.HOUR - ch.HOUR
    while start <= newest:
        end, body = min(start + (PAGE - 1) * ch.HOUR, newest), None
        for _ in range(2):
            sleep(max(0.0, due - clock()))
            due = clock() + PAUSE
            body = one_page(http, start, end)
            if body is not None:
                break
        if body is None:
            raise Refused
        for moment, price in zip(body.get("t") or [], body.get("c") or [], strict=True):
            if not start <= moment <= end or moment % ch.HOUR:
                raise Refused
            if float(price) > 0:
                found[int(moment)] = float(price)
        start = end + ch.HOUR
    return sorted(found.items())


def one_page(http, start: int, end: int) -> dict | None:
    try:
        resp = http.get(ch.endpoints.CHECK_CANDLES, timeout=(5, 15), headers=HEADERS, allow_redirects=False,
                        params={"symbol": "USDTIRT", "resolution": "60", "from": start, "to": end})
        body = resp.json() if resp.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        return None
    return body if isinstance(body, dict) and body.get("s") in ("ok", "no_data") else None


def made_up_candles(now: float) -> list:
    rng, level, out = random.Random(ch.DRAW_SEED), 0.0, []
    for start in range(int(START.timestamp()), int(now) - ch.HOUR, ch.HOUR):
        level += rng.gauss(0, 0.002)
        out.append((start, math.exp(level)))
    return out


def load_feed(env) -> dict:
    read, live = ch.reader(env), {}
    for code in FEED_CODES:
        merged: dict = {}
        for ref in ch.SNAPSHOTS:
            merged |= ch.samples(read(ref, f"v1/intraday/{code}"))
        live[code] = sorted(merged.items())
    return {"codes": read(ch.SNAPSHOTS[-1], "v1/daily.json")["codes"], "live": live}


def gather(command: str, env, now: float) -> dict:
    with ThreadPoolExecutor(3) as pool:
        feed = pool.submit(load_feed, env)
        record = pool.submit(saved_record.load, env["GITHUB_REPOSITORY"])
        gold = None if command == "record" else pool.submit(ch.fetch_world, requests, now)
        candles = fetch_candles(requests, now) if command == "run" else made_up_candles(now)
        return prepare(feed.result(), record.result()) | {"candles": candles, "gold": gold and gold.result()}


def close_gaps(recorded: dict, codes: dict) -> dict:
    found: dict = {}
    for code, by_day in recorded.items():
        for day, points in by_day.items():
            for name, shift, side in (("sell", 0, 1), ("buy", 0, 0), ("dayBefore", -1, 1), ("dayAfter", 1, 1)):
                pair = codes[code].get((day + shift * DAY).isoformat())
                if pair and pair[side]:
                    gap = abs(points[-1][1] / pair[side] - 1)
                    for group in ("all", code, day.strftime("%Y-%m")):
                        found.setdefault(group, {}).setdefault(name, []).append(gap)
    return {group: {name: {"n": len(gaps), "equal": fmean(g < 1e-9 for g in gaps), "median": median(gaps),
                           "within1": fmean(g <= 0.01 for g in gaps)} for name, gaps in sides.items()}
            for group, sides in found.items()}


def trial_call(now: float) -> str:
    end = int(now // ch.HOUR) * ch.HOUR - ch.HOUR
    try:
        resp = requests.get(ch.endpoints.CHECK_CANDLES, timeout=(5, 15), headers=HEADERS, allow_redirects=False,
                            params={"symbol": "USDTIRT", "resolution": "60", "from": end - 3 * ch.HOUR, "to": end})
        kind = resp.headers.get("Content-Type", "").split(";")[0]
        return f"{resp.status_code} {kind} {str(resp.json().get('s')) if kind.endswith('json') else ''}"
    except (requests.RequestException, ValueError) as e:
        return type(e).__name__


def record(data: dict, log) -> dict:
    return record_checks(data) | {"closeGaps": close_gaps(data["recorded"], data["codes"]),
                                  "trial": trial_call(time.time())}


def rehearse(data: dict, log) -> dict:
    decide(data, log, gated=False)
    return {}


COMMANDS = {"record": record, "rehearse": rehearse, "run": decide}


def main(argv=None, env=None, log=print, load=gather) -> int:
    command = (sys.argv[1:] if argv is None else argv)[0]
    env, started, body, code = os.environ if env is None else env, time.monotonic(), {}, 0
    try:
        data = load(command, env, time.time())
        waited = time.monotonic() - started
        log(f"study: inputs ready after {waited:.0f} seconds")
        if waited > MAX_READ_SECONDS:
            raise TimeoutError
        body = COMMANDS[command](data, log)
    except (Exception, SystemExit) as e:
        log(f"study: failed ({type(e).__name__})")
        body, code = {"failed": traceback.format_exc()}, 1
    sealed = ch.seal(body, env, Path(".study-out") / command) if body else 0
    log(f"study: {command} sealed {sealed} seconds {time.monotonic() - started:.0f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
