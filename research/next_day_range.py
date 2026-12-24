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
from datetime import date, timedelta
from multiprocessing import Pool
from operator import itemgetter
from pathlib import Path
from statistics import fmean, pvariance

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import accuracy_report
import gheymat_ai
import gheymat_forecast as fc
import gheymat_reader
import gheymat_seal

SNAPSHOT = "70e8b4b7e6d9475368eda33c4c8086683ebcc600"
HISTORY_END = date(2026, 12, 23)
WRONG_UNIT = math.log(2)
MAX_REPEATS = 1 - fc.BAND
NAMES = ("follows", "fixed", "even")
STATES = ("low", "mid", "high")
COVERAGE_WHOLE, COVERAGE_LAST = (0.78, 0.82), (0.75, 0.85)
LAST_WEEKS = 52
BLOCK_WEEKS = 4
DRAWS = 20000
DRAW_SEED = 20261224
SATURDAY = 5
WORKERS = 4
OWNER_KEY, STUDY_KEY = "GHEYMAT_OWNER_PUBKEY", "STUDY_PUBKEY"


def closes_of(codes: dict) -> dict:
    return {code: {d: p for d, p in fc.clean_series(gheymat_ai.points_from_series(series)) if d <= HISTORY_END}
            for code, series in sorted(codes.items())}


def open_days(closes: dict) -> list[date]:
    coins, out, last = [closes[c] for c in fc.COINS if c in closes], [], {}
    for day in sorted({d for prices in coins for d in prices}):
        now = {i: prices[day] for i, prices in enumerate(coins) if day in prices}
        if day.weekday() != fc.FRIDAY and any(last.get(i) != price for i, price in now.items()):
            out.append(day)
        last |= now
    return out


def same_unit(points: list[tuple[date, float]]) -> tuple[list[tuple[date, float]], set[date]]:
    out, breaks, factor, last = [], set(), 1.0, None
    for day, price in points:
        if last is not None and abs(math.log(price / last)) > WRONG_UNIT:
            factor *= last / price
            breaks.add(day)
        out.append((day, price * factor))
        last = price
    return out, breaks


def next_day_returns(series: fc.Series, days: list[date], breaks: set[date]) -> list[tuple]:
    after = dict(zip(days, days[1:]))
    return [(a, b, math.log(q / p), s)
            for a, b, p, q, s in zip(series.dates, series.dates[1:], series.prices, series.prices[1:], series.sigma)
            if after[a] == b and b not in breaks]


def window_of(returns: list[tuple], day: date) -> list[tuple]:
    first = bisect_left(returns, day - timedelta(days=fc.LOOKBACK_DAYS), key=itemgetter(0))
    return returns[first:bisect_right(returns, day, key=itemgetter(1))]


def bands_at(series: fc.Series, returns: list[tuple], day: date) -> dict | None:
    sigma, window = series.sigma_at(day), window_of(returns, day)
    follows = fc.band_at(window, day, sigma, fc.DEFAULT_METHOD)
    if follows is None or sum(r == 0 for _, _, r, _ in window) >= MAX_REPEATS * len(window):
        return None
    fixed = fc.quantile(sorted(abs(r) for _, _, r, _ in window), fc.BAND)
    even = fc.quantile(sorted(abs(r) / s for _, _, r, s in window), fc.BAND) * sigma
    return {"follows": (follows[0], follows[2]), "fixed": (-fixed, fixed), "even": (-even, even)}


def code_rows(job: tuple) -> dict:
    code, prices, days = job
    points, breaks = same_unit([(d, prices[d]) for d in days if d in prices])
    series = fc.Series(points)
    returns = next_day_returns(series, days, breaks)
    rows, held_back = [], 0
    states = dict(zip(series.dates, series.regimes()))
    for i, (day, target, moved, _) in enumerate(returns):
        if len(window_of(returns, day)) < fc.MIN_RETURNS_FOR_BAND:
            continue
        bands = bands_at(series, returns, day)
        if bands is None:
            held_back += 1
        else:
            still = i >= 2 and returns[i - 1][2] == returns[i - 2][2] == 0
            rows.append({"code": code, "day": target, "moved": moved, "state": states[day], "still": still,
                         "bands": bands})
    return {"code": code, "rows": rows, "wrongUnit": len(breaks), "heldBack": held_back}


def loss(row: dict, name: str) -> tuple[float, float, float]:
    low, high = row["bands"][name]
    return (fc.interval_score(math.exp(low), math.exp(high), math.exp(row["moved"])),
            float(low <= row["moved"] <= high), math.exp(high) - math.exp(low))


def day_means(rows: list[dict]) -> dict:
    by_day: dict = {}
    for row in rows:
        by_day.setdefault(row["day"], []).append([v for name in NAMES for v in loss(row, name)])
    return {day: [fmean(column) for column in zip(*found)] for day, found in sorted(by_day.items())}


def week_of(day: date) -> date:
    return day - timedelta(days=(day.weekday() - SATURDAY) % 7)


def resampled(days: dict) -> list[list[float]]:
    weeks: dict = {}
    for day, values in days.items():
        slot = weeks.setdefault(week_of(day), [0.0] * (len(values) + 1))
        for k, value in enumerate((*values, 1.0)):
            slot[k] += value
    totals = [[0.0] * len(next(iter(weeks.values())))]
    for week in sorted(weeks):
        totals.append([a + b for a, b in zip(totals[-1], weeks[week])])
    n, rng, out = len(weeks), random.Random(DRAW_SEED), []
    size = min(BLOCK_WEEKS, n)
    for _ in range(DRAWS):
        total, left = [0.0] * len(totals[0]), n
        while left:
            start, take = rng.randrange(n - size + 1), min(size, left)
            total = [t + b - a for t, a, b in zip(total, totals[start], totals[start + take])]
            left -= take
        out.append(total)
    return out


def interval(values: list[float], tail: float) -> list[float]:
    ordered = sorted(values)
    return [fc.quantile(ordered, tail), fc.quantile(ordered, 1 - tail)]


def measure(rows: list[dict]) -> dict:
    if not rows:
        return {"codeDays": 0, "days": 0}
    days = day_means(rows)
    means = [fmean(column) for column in zip(*days.values())]
    moving = day_means([r for r in rows if r["moved"]])
    out = {"codeDays": len(rows), "days": len(days), "weeks": len({week_of(d) for d in days}),
           "codes": len({r["code"] for r in rows}), "first": min(days).isoformat(), "last": max(days).isoformat(),
           "repeated": fmean(r["moved"] == 0 for r in rows), "meanMove": fmean(abs(r["moved"]) for r in rows)}
    draws = resampled(days)
    for k, name in enumerate(NAMES):
        out[name] = {"score": means[3 * k], "coverage": means[3 * k + 1], "width": means[3 * k + 2],
                     "coverageMoving": fmean(v[3 * k + 1] for v in moving.values()) if moving else None}
    fixed = 3 * NAMES.index("fixed")
    for k, name in enumerate(NAMES):
        if name != "fixed":
            gains = [1 - d[3 * k] / d[fixed] for d in draws]
            out[name] |= {"gain": 1 - means[3 * k] / means[fixed], "interval95": interval(gains, 0.025),
                          "interval995": interval(gains, 0.0025)}
    covered = [d[1] / d[-1] for d in draws]
    spread = pvariance(covered)
    out["follows"]["coverage95"] = interval(covered, 0.025)
    out["independentDays"] = means[1] * (1 - means[1]) / spread if spread else None
    return out


def verdict(earlier: dict, recent: dict, whole: dict) -> dict:
    checks = {"gainEarlier": earlier["follows"]["interval995"][0] > 0, "gainRecent": recent["follows"]["gain"] > 0,
              "coverage": COVERAGE_WHOLE[0] <= whole["follows"]["coverage"] <= COVERAGE_WHOLE[1],
              "coverageRecent": COVERAGE_LAST[0] <= recent["follows"]["coverage"] <= COVERAGE_LAST[1]}
    return {**checks, "passes": all(checks.values())}


def holds_without_repeats(recent: dict, whole: dict) -> bool:
    return (COVERAGE_WHOLE[0] <= whole["follows"]["coverageMoving"] <= COVERAGE_WHOLE[1]
            and COVERAGE_LAST[0] <= recent["follows"]["coverageMoving"] <= COVERAGE_LAST[1])


def state_sizes(rows: list[dict]) -> dict:
    sizes: dict = {}
    for row in rows:
        sizes.setdefault(row["code"], {}).setdefault(row["state"], []).append(abs(row["moved"]))
    full = {c: {s: fmean(found[s]) for s in STATES} for c, found in sizes.items() if all(s in found for s in STATES)}
    return {"byCode": full, "codesRising": sum(f["low"] < f["mid"] < f["high"] for f in full.values()),
            "codes": len(full), "means": {s: fmean(f[s] for f in full.values()) for s in STATES} if full else None}


def study(codes: dict, mapper=map) -> dict:
    closes = closes_of(codes)
    days = open_days(closes)
    found = list(mapper(code_rows, [(code, prices, days) for code, prices in closes.items()]))
    rows = [row for f in found for row in f["rows"]]
    edge = sorted({week_of(r["day"]) for r in rows})[-LAST_WEEKS]
    earlier, recent = [r for r in rows if week_of(r["day"]) < edge], [r for r in rows if week_of(r["day"]) >= edge]
    measured = {"earlier": measure(earlier), "recent": measure(recent), "whole": measure(rows)}
    picks = {"coins": lambda r: r["code"] in fc.COINS, "currencies": lambda r: r["code"] not in fc.COINS,
             "saturdays": lambda r: r["day"].weekday() == SATURDAY, "afterStillDays": lambda r: r["still"],
             **{f"state_{s}": lambda r, s=s: r["state"] == s for s in STATES}}
    return {"openDays": len(days), "wrongUnit": {f["code"]: f["wrongUnit"] for f in found if f["wrongUnit"]},
            "heldBack": {f["code"]: [f["heldBack"], len(f["rows"])] for f in found}, **measured,
            "verdict": verdict(**measured), "holdsWithoutRepeats": holds_without_repeats(recent=measured["recent"],
                                                                                          whole=measured["whole"]),
            "readings": {name: {"earlier": measure([r for r in earlier if pick(r)]),
                                "recent": measure([r for r in recent if pick(r)])} for name, pick in picks.items()},
            "stateSizes": {"earlier": state_sizes(earlier), "recent": state_sizes(recent)}}


def run(codes: dict) -> dict:
    with Pool(WORKERS) as pool:
        return study(codes, pool.map)


def rehearse(codes: dict) -> dict:
    rng, made = random.Random(DRAW_SEED), {}
    for code, prices in closes_of(codes).items():
        level, last, series = 1e6, None, {}
        for day, price in prices.items():
            level *= math.exp(rng.gauss(0, 0.01)) if price != last else 1
            series[day.isoformat()], last = [None, level], price
        made[code] = series
    run(made)
    return {}


def fetch(env, target: Path, log, http=requests) -> int:
    sealer, logical = gheymat_reader.Reader.from_env(), "v1/daily.json"
    path = sealer.opaque_path(logical)
    resp = http.get(f"https://api.github.com/repos/{env['GITHUB_REPOSITORY']}/contents/{path}",
                    params={"ref": SNAPSHOT}, timeout=(5, 30), allow_redirects=False,
                    headers={"Authorization": f"Bearer {env['GH_TOKEN']}", "Accept": "application/vnd.github.raw+json"})
    resp.raise_for_status()
    with tempfile.TemporaryDirectory() as work:
        saved = Path(work) / path
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(resp.content)
        codes = gheymat_seal.load_published(Path(work), logical, sealer)["codes"]
    target.write_text(json.dumps(codes), encoding="utf-8")
    log(f"study: inputs ready, codes {len(codes)}")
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


COMMANDS = {"rehearse": rehearse, "run": run}


def main(argv=None, env=None, log=print) -> int:
    command, source = (sys.argv[1:] if argv is None else argv)[:2]
    env, started, body, code = os.environ if env is None else env, time.monotonic(), {}, 0
    try:
        if command == "fetch":
            return fetch(env, Path(source), log)
        body = COMMANDS[command](json.loads(Path(source).read_text(encoding="utf-8")))
    except (Exception, SystemExit) as e:
        log(f"study: failed ({type(e).__name__})")
        body, code = {"failed": traceback.format_exc()}, 1
    if command != "fetch":
        sealed = seal(body, env, Path(".study-out") / command) if body else 0
        log(f"study: {command} sealed {sealed} seconds {time.monotonic() - started:.0f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
