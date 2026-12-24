#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import os
import random
import sys
import tempfile
import time
import traceback
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import fmean, median
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import accuracy_report
import endpoints
import forecast_learner
import gheymat_ai
import gheymat_forecast as fc
import gheymat_reader
import gheymat_seal

TEHRAN = ZoneInfo("Asia/Tehran")
SNAPSHOTS = ("ef51550608097a3a3e92aa7c1257aa17d0d354f7",
             "2288ee4c927cf4788574b3a4d99e6b8672a10589",
             "fb50ded98eb5cb398fe3ee0f2b36feb02b6809c6",
             "fffa5c63560b0055b630b542b8cd8fcfdcde0df0",
             "313dabaaa73af4ded6a7a4105897a6696d6cc994",
             "d0f09da7041f91c3aa6b966f53daa25b511e9b6b",
             "70e8b4b7e6d9475368eda33c4c8086683ebcc600")
HISTORY_END = date(2026, 12, 23)
LIVE_SINCE = date(2026, 11, 12)
CANDLES_FROM = datetime(2021, 11, 1, tzinfo=ZoneInfo("UTC"))
COIN_CLOSE, CURRENCY_CLOSE = (20, 30), (24, 0)
FORECAST_TIME = (3, 30)
HOUR = 3600
PAGE = 1500
MAX_CANDLE_AGE = 6 * HOUR
MAX_CLOSED_DAYS = 21
MIN_CLOSES = 520
BURN_IN = 60
SHRINK = 60
MAX_MOVE = accuracy_report.JUMP
RECENT_WEEKS = 26
BLOCK_WEEKS = 4
DRAWS = 4000
DRAW_SEED = 20261224
SATURDAY = 5
GRAM = "gram"
LIVE_CODES = (GRAM, *fc.COINS)
TIMING_CODES = ("usd", "eur", *fc.COINS)
OPENING = (8, 0)
OWNER_KEY, STUDY_KEY = "GHEYMAT_OWNER_PUBKEY", "STUDY_PUBKEY"


def at(day: date, clock: tuple[int, int]) -> float:
    hour, minute = clock
    start = datetime(day.year, day.month, day.day, tzinfo=TEHRAN)
    if hour == 24:
        return (start + timedelta(days=1)).timestamp()
    return start.replace(hour=hour, minute=minute).timestamp()


def week_of(day: date) -> date:
    return day - timedelta(days=(day.weekday() - SATURDAY) % 7)


class World:
    def __init__(self, candles):
        rows = sorted({int(start): float(close) for start, close in candles}.items())
        self.ends = [start + HOUR for start, _ in rows]
        self.closes = [close for _, close in rows]

    def price(self, moment: float) -> float | None:
        i = bisect_right(self.ends, moment) - 1
        return self.closes[i] if i >= 0 and moment - self.ends[i] <= MAX_CANDLE_AGE else None

    def move(self, start: float, end: float) -> float | None:
        first, last = self.price(start), self.price(end)
        return math.log(last / first) if first and last else None


def session_days(codes: dict) -> list[date]:
    rows: dict = {}
    for code, series in codes.items():
        for day, pair in series.items():
            rows.setdefault(day, {})[code] = tuple(pair)
    out, previous = [], None
    for day in sorted(rows):
        parsed = date.fromisoformat(day)
        if parsed.weekday() != fc.FRIDAY and rows[day] != previous and parsed <= HISTORY_END:
            out.append(parsed)
        previous = rows[day]
    return out


def last_close(prices: dict, sessions: list[date], day: date) -> date | None:
    i = bisect_left(sessions, day) - 1
    if i < 0 or sessions[i] not in prices or (day - sessions[i]).days > MAX_CLOSED_DAYS:
        return None
    last = later = sessions[i]
    while (later := later + timedelta(days=1)) < day:
        if prices.get(later, prices[last]) != prices[last]:
            last = later
    return last


def daily_pairs(prices: dict, sessions: list[date], world: World, clock: tuple[int, int],
                targets: list[date] | None = None, moment: tuple[int, int] = FORECAST_TIME) -> list[dict]:
    out = []
    for day in targets or sessions:
        last = last_close(prices, sessions, day)
        if last is None or day not in prices:
            continue
        moved = world.move(at(last, clock), at(day, moment))
        if moved is None:
            continue
        out.append({"day": day, "last": last, "basis": prices[last], "actual": prices[day], "world": moved,
                    "local": math.log(prices[day] / prices[last])})
    return out


class Betas:
    def __init__(self, pairs: list[dict]):
        self.days, self.values, self.counts = [], [], []
        both = own = 0.0
        for n, pair in enumerate((p for p in pairs if abs(p["local"]) <= MAX_MOVE), 1):
            both += pair["world"] * pair["local"]
            own += pair["world"] ** 2
            self.days.append(pair["day"])
            self.counts.append(n)
            self.values.append(both / own * n / (n + SHRINK) if own else 0.0)

    def before(self, day: date) -> float | None:
        i = bisect_left(self.days, day) - 1
        return self.values[i] if i >= 0 and self.counts[i] >= BURN_IN else None


def next_day_rows(code: str, pairs: list[dict], betas: Betas) -> list[dict]:
    out = []
    for pair in pairs:
        beta = betas.before(pair["day"])
        if beta is None or abs(pair["local"]) > MAX_MOVE:
            continue
        out.append({**pair, "code": code, "week": week_of(pair["day"]), "beta": beta,
                    "closedDays": (pair["day"] - pair["last"]).days - 1,
                    "bands": {"shift": [beta * pair["world"]] * 3, "noChange": [0.0] * 3}})
    return out


def weekly_rows(code: str, series: fc.Series, sessions: list[date], world: World, betas: Betas,
                clock: tuple[int, int]) -> list[dict]:
    prices = dict(zip(series.dates, series.prices))
    out, day = [], week_of(series.dates[0]) + timedelta(days=7)
    slack = timedelta(days=fc.TARGET_SLACK_DAYS)
    while day <= HISTORY_END:
        saturday, day = day, day + timedelta(days=7)
        eve = saturday - timedelta(days=1)
        basis = series.close_on_or_before(eve, eve - slack)
        last, beta = last_close(prices, sessions, saturday), betas.before(saturday)
        if basis is None or last is None or beta is None:
            continue
        target = basis[0] + timedelta(days=fc.HORIZON_DAYS)
        actual = series.close_on_or_before(target, target - slack)
        moved = world.move(at(last, clock), at(saturday, FORECAST_TIME))
        band = fc.method_band(series, basis[0], fc.DEFAULT_METHOD)
        flat = forecast_learner.no_change_band(series, basis[0])
        if target > HISTORY_END or actual is None or actual[0] <= basis[0] or None in (moved, band, flat):
            continue
        out.append({"code": code, "week": saturday, "basis": basis[1], "actual": actual[1], "world": moved,
                    "local": math.log(actual[1] / basis[1]), "beta": beta,
                    "bands": {"shift": [v + beta * moved for v in band], "default": list(band), "noChange": flat}})
    return out


def loss(row: dict, method: str, key: str) -> float:
    low, middle, high = (row["basis"] * math.exp(v) for v in row["bands"][method])
    if key == "range":
        return fc.interval_score(low, high, row["actual"]) / row["basis"]
    return abs(middle - row["actual"]) / row["actual"]


def gain(rows: list[dict], method: str, reference: str, key: str) -> dict:
    weekly: dict = {}
    for row in rows:
        slot = weekly.setdefault(row["week"], [0.0, 0.0])
        slot[0] += loss(row, reference, key)
        slot[1] += loss(row, method, key)
    pairs = [weekly[w] for w in sorted(weekly)]
    size, rng = min(BLOCK_WEEKS, len(pairs)), random.Random(DRAW_SEED)
    draws = []
    for _ in range(DRAWS):
        base = other = 0.0
        picked = []
        while len(picked) < len(pairs):
            start = rng.randrange(len(pairs) - size + 1)
            picked += pairs[start:start + size]
        for a, b in picked[:len(pairs)]:
            base += a
            other += b
        if base:
            draws.append(1 - other / base)
    if not draws:
        return {"gain": None, "low": None, "high": None, "strictLow": None, "strictHigh": None, "skipped": DRAWS}
    draws.sort()
    return {"gain": 1 - sum(b for _, b in pairs) / sum(a for a, _ in pairs),
            "low": fc.quantile(draws, 0.025), "high": fc.quantile(draws, 0.975),
            "strictLow": fc.quantile(draws, 0.0125), "strictHigh": fc.quantile(draws, 0.9875), "skipped": DRAWS - len(draws)}


def right_sign(rows: list[dict]) -> dict:
    moved = [r["world"] * r["local"] > 0 for r in rows if r["world"] and r["local"]]
    return {"n": len(moved), "share": fmean(moved) if moved else None}


def measure(rows: list[dict], references: tuple, keys: tuple) -> dict:
    if not rows:
        return {"rows": 0, "weeks": 0}
    methods = ("shift", *references)
    out = {"rows": len(rows), "weeks": len({r["week"] for r in rows}), "codes": sorted({r["code"] for r in rows}),
           "first": min(r["week"] for r in rows).isoformat(), "last": max(r["week"] for r in rows).isoformat(),
           "sign": right_sign(rows), "meanBeta": fmean(r["beta"] for r in rows),
           "typicalWorldMove": median(abs(r["world"]) for r in rows),
           "means": {m: {k: fmean(loss(r, m, k) for r in rows) for k in keys} for m in methods},
           "gains": {f"{k}Vs{ref}": gain(rows, "shift", ref, k) for ref in references for k in keys}}
    if "range" in keys:
        out["coverage"] = {m: fmean(r["bands"][m][0] <= r["local"] <= r["bands"][m][2] for r in rows)
                           for m in methods}
    return out


def verdict(earlier: dict, recent: dict) -> bool:
    return (earlier["gains"]["middleVsnoChange"]["low"] > 0
            and recent["gains"]["middleVsnoChange"]["gain"] > 0)


def split(rows: list[dict], edge: date) -> tuple[list[dict], list[dict]]:
    return [r for r in rows if r["week"] < edge], [r for r in rows if r["week"] >= edge]


def judge(rows: list[dict], references: tuple, keys: tuple) -> dict:
    parts = split(rows, sorted({r["week"] for r in rows})[-RECENT_WEEKS])
    earlier, recent = (measure(part, references, keys) for part in parts)
    groups = {"byCode": lambda r: r["code"]}
    if "closedDays" in rows[0]:
        groups["byClosure"] = lambda r: "ordinary" if not r["closedDays"] else "closed"
    out = {"earlier": earlier, "recent": recent, "passes": verdict(earlier, recent)}
    for name, key in groups.items():
        out[name] = {g: {p: measure([r for r in part if key(r) == g], references, keys)
                         for p, part in zip(("earlier", "recent"), parts)}
                     for g in sorted({key(r) for r in rows})}
    return out


def by_local_day(points: list) -> dict:
    out: dict = {}
    for stamp, price in sorted(points):
        out.setdefault(datetime.fromtimestamp(stamp, TEHRAN).date(), []).append((stamp, price))
    return out


def live_basis(points: list, code: str, last: date, moment: float) -> tuple[float, float] | None:
    known = [p for p in points if p[0] <= moment]
    settled = [p for p in known if p[0] < at(last, (24, 0))]
    if not settled or settled[-1][0] < at(last, (0, 0)):
        return None
    since, price = settled[-1]
    if code in fc.COINS:
        since = min(since, at(last, COIN_CLOSE))
    for stamp, later in known[len(settled):]:
        if later != price:
            since, price = stamp, later
    return since, price


def live_check(live: dict, sessions: list[date], world: World, betas: dict) -> dict:
    found = {}
    for code in LIVE_CODES:
        points = sorted(live.get(code, []))
        days, rows, carried = by_local_day(points), [], 0
        for last, day in zip(sessions, sessions[1:]):
            opened = [p for p in days.get(day, []) if p[0] >= at(day, OPENING)]
            moment = at(day, FORECAST_TIME)
            start = live_basis(points, code, last, moment)
            if last < LIVE_SINCE or start is None or not opened:
                continue
            known = [betas[c].before(day) for c in ((code,) if code in betas else betas)]
            moved = world.move(start[0], moment)
            if moved is None or not known or None in known:
                continue
            basis = start[1]
            carried += opened[0][1] == basis
            shifted = basis * math.exp(fmean(known) * moved)
            rows.append({"day": day.isoformat(), "closedDays": (day - last).days - 1, "world": moved,
                         "beta": fmean(known), "basis": basis, "shifted": shifted, "first": opened[0][1],
                         "close": opened[-1][1]})
        found[code] = {"days": len(rows), "firstSameAsBefore": carried, "rows": rows} | {
            part: {"shift": fmean(abs(r["shifted"] / r[part] - 1) for r in rows),
                   "noChange": fmean(abs(r["basis"] / r[part] - 1) for r in rows),
                   "sign": right_sign([{"world": r["world"], "local": math.log(r[part] / r["basis"])} for r in rows])}
            for part in ("first", "close") if rows}
    return found


def around_no_change(rows: list[dict]) -> list[dict]:
    return [{**r, "bands": {"shift": [v + r["beta"] * r["world"] for v in r["bands"]["noChange"]],
                            "noChange": r["bands"]["noChange"]}} for r in rows]


def usable(codes: dict) -> dict:
    closes = {code: [c for c in fc.clean_series(gheymat_ai.points_from_series(series)) if c[0] <= HISTORY_END]
              for code, series in sorted(codes.items())}
    return {code: rows for code, rows in closes.items() if len(rows) >= MIN_CLOSES}


def group_rows(closes: dict, sessions: list[date], world: World, clock: tuple[int, int], targets=None):
    next_day, weekly, betas, jumps = [], [], {}, {}
    for code, rows in closes.items():
        pairs = daily_pairs(dict(rows), sessions, world, clock, targets)
        betas[code] = Betas(pairs)
        jumps[code] = sum(abs(p["local"]) > MAX_MOVE for p in pairs)
        next_day += next_day_rows(code, pairs, betas[code])
        weekly += weekly_rows(code, fc.Series(rows), sessions, world, betas[code], clock)
    return next_day, weekly, betas, jumps


def study(data: dict) -> dict:
    codes, world = data["codes"], World(data["world"])
    closes, any_change = usable(codes), session_days(codes)
    out = {"leftOut": sorted(set(codes) - set(closes)), "daysWithAnyChange": len(any_change)}
    for group, coins, clock in (("primary", True, COIN_CLOSE), ("currencies", False, CURRENCY_CLOSE)):
        sessions = session_days({c: s for c, s in codes.items() if (c in fc.COINS) == coins})
        chosen = {c: rows for c, rows in closes.items() if (c in fc.COINS) == coins}
        next_day, weekly, betas, jumps = group_rows(chosen, sessions, world, clock)
        out[group] = {"sessions": len(sessions), "jumpsLeftOut": jumps,
                      "nextDay": judge(next_day, ("noChange",), ("middle",)),
                      "weekly": judge(weekly, ("default", "noChange"), ("middle", "range")),
                      "weeklyAroundNoChange": judge(around_no_change(weekly), ("noChange",), ("middle", "range"))}
        if coins:
            repeated, _, _, _ = group_rows(chosen, sessions, world, clock, any_change)
            out[group]["nextDayWithRepeatedDays"] = judge(repeated, ("noChange",), ("middle",))
            out["live"] = live_check(data["live"], sessions, world, betas)
    return out


def check(data: dict) -> dict:
    rows: dict = {}
    for series in data["codes"].values():
        for day in series:
            rows.setdefault(day, 0)
            rows[day] += 1
    sessions = set(session_days(data["codes"]))
    weekdays = {}
    for day in rows:
        parsed = date.fromisoformat(day)
        slot = weekdays.setdefault(parsed.strftime("%a"), {"rows": 0, "changed": 0})
        slot["rows"] += 1
        slot["changed"] += parsed in sessions
    starts = sorted(int(start) for start, _ in data["world"])
    return {"weekdays": weekdays, "fridays": friday_changes(data["codes"]),
            "history": {c: [min(s), max(s), len(s)] for c, s in data["codes"].items()},
            "world": {"candles": len(starts), "first": starts[0], "last": starts[-1],
                      "widestGapHours": max(b - a for a, b in zip(starts, starts[1:])) / HOUR},
            "timing": {code: timing(data["codes"].get(code, {}), data["live"].get(code, [])) for code in TIMING_CODES},
            "liveDays": {code: {d.isoformat(): [len(p), clock_text(p[0][0]), clock_text(p[-1][0])]
                                for d, p in by_local_day(points).items()} for code, points in data["live"].items()}}


def rehearse(data: dict, study=study) -> dict:
    rng, level, made = random.Random(DRAW_SEED), 0.0, []
    for start, _ in data["world"]:
        level += rng.gauss(0, 0.002)
        made.append((start, math.exp(level)))
    study({**data, "world": made})
    return {}


def friday_changes(codes: dict) -> dict:
    out = {}
    for code in TIMING_CODES:
        series = codes.get(code, {})
        pairs = [(series[d], series.get((date.fromisoformat(d) - timedelta(days=1)).isoformat()))
                 for d in series if date.fromisoformat(d).weekday() == fc.FRIDAY]
        out[code] = {"rows": len(pairs), "changed": sum(a != b for a, b in pairs if b is not None)}
    return out


def clock_text(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, TEHRAN).strftime("%H:%M")


def timing(series: dict, points: list) -> dict:
    days, out = by_local_day(points), {}
    for day, samples in days.items():
        for shift in (0, 1):
            pair = series.get((day + timedelta(days=shift)).isoformat())
            if day.weekday() == fc.FRIDAY or not pair:
                continue
            close = pair[1] if pair[1] is not None else pair[0]
            kind = "thursday" if day.weekday() == fc.FRIDAY - 1 else "ordinary"
            for hour in range(9, 25):
                known = [price for stamp, price in samples if stamp <= at(day, (hour, 0))]
                if known:
                    out.setdefault(f"{kind}+{shift}", {}).setdefault(hour, []).append(abs(known[-1] / close - 1))
    return {kind: {h: {"days": len(v), "equal": sum(x < 1e-9 for x in v), "medianGap": median(v), "meanGap": fmean(v)}
                   for h, v in hours.items()} for kind, hours in out.items()}


def fetch_world(http, now: float, sleep=time.sleep) -> list:
    found, start = {}, int(CANDLES_FROM.timestamp())
    while start < now:
        end = start + PAGE * HOUR
        for attempt in range(3):
            sleep(0.4 + 2 * attempt)
            resp = http.get(endpoints.CANDLES_DEEP, timeout=(5, 20),
                            params={"type": "1hour", "symbol": "PAXG-USDT", "startAt": start, "endAt": end})
            body = resp.json() if resp.status_code == 200 else {}
            if body.get("code") == "200000":
                break
        else:
            raise RuntimeError("candles")
        for row in body.get("data") or []:
            if float(row[2]) > 0:
                found[int(row[0])] = float(row[2])
        start = end
    return sorted(found.items())


def reader(env, http=requests):
    sealer = gheymat_reader.Reader.from_env()

    def read(ref: str, logical: str):
        path = sealer.opaque_path(logical)
        resp = http.get(f"https://api.github.com/repos/{env['GITHUB_REPOSITORY']}/contents/{path}",
                        params={"ref": ref}, timeout=(5, 20), allow_redirects=False,
                        headers={"Authorization": f"Bearer {env['GH_TOKEN']}",
                                 "Accept": "application/vnd.github.raw+json"})
        if resp.status_code != 200:
            return None
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(resp.content)
            return gheymat_seal.load_published(Path(work), logical, sealer)

    return read


def samples(doc) -> dict:
    out = {}
    for point in (doc or {}).get("points", []):
        price = next((point[k] for k in ("sell", "buy", "price") if point.get(k)), None)
        if price:
            out[datetime.fromisoformat(point["ts"].replace("Z", "+00:00")).timestamp()] = float(price)
    return out


def fetch(env, target: Path, log, read=None, http=requests) -> int:
    read = read or reader(env)
    daily = read(SNAPSHOTS[-1], "v1/daily.json")
    live: dict = {}
    for code in dict.fromkeys((*LIVE_CODES, *TIMING_CODES)):
        merged: dict = {}
        for ref in SNAPSHOTS:
            merged |= samples(read(ref, f"v1/intraday/{code}"))
        live[code] = sorted(merged.items())
    data = {"codes": daily["codes"], "live": live, "world": fetch_world(http, at(HISTORY_END, (24, 0)))}
    target.write_text(json.dumps(data), encoding="utf-8")
    log(f"study: inputs ready, codes {len(data['codes'])} live {sum(bool(v) for v in live.values())}")
    return 0


def seal(body: dict, env, folder: Path) -> int:
    payload, sealed = json.dumps(body, default=str).encode("utf-8"), 0
    for name in (OWNER_KEY, STUDY_KEY):
        key = (env.get(name) or "").strip()
        if accuracy_report.valid_public_key(key):
            accuracy_report._write_atomic(folder / name.split("_")[-2].lower() / "result.bin",
                                          accuracy_report.encrypt_report(key, payload))
            sealed += 1
    return sealed


def main(argv=None, env=None, log=print, study=study) -> int:
    command, source = (sys.argv[1:] if argv is None else argv)[:2]
    started = time.monotonic()
    env = os.environ if env is None else env
    try:
        if command == "fetch":
            return fetch(env, Path(source), log)
        data = json.loads(Path(source).read_text(encoding="utf-8"))
        body, code = {"check": check, "rehearse": lambda found: rehearse(found, study), "run": study}[command](data), 0
    except (Exception, SystemExit) as e:
        log(f"study: failed ({type(e).__name__})")
        body, code = {"failed": traceback.format_exc()}, 1
    if command != "fetch":
        sealed = seal(body, env, Path(".study-out") / command) if body else 0
        log(f"study: {command} sealed {sealed} seconds {time.monotonic() - started:.0f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
