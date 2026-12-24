#!/usr/bin/env python3
from __future__ import annotations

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
from datetime import time as clock
from multiprocessing import Pool
from pathlib import Path
from statistics import fmean, median

sys.path.insert(0, str(Path(__file__).resolve().parent))
import closed_hours as ch
import live_prices as lp
import saved_record

fc, nd, DAY = lp.fc, lp.nd, lp.DAY
SIGNAL = lp.SIGNAL
FIRST_DAY, LAST_DAY = date(2025, 10, 20), date(2026, 12, 23)
SETTLED = clock(20, 0)
FROZEN_HOURS = timedelta(hours=8)
MIN_DAYS = 120
BLOCK_WEEKS = 2
DRAWS, DRAW_SEED = 10_000, 20261225
STRICT, USUAL = 0.993, 0.95
CLOSE_BY = 45
PUBLISHED_FROM = date(2026, 11, 1)
STEPS = ("previousClose", "start", "end", "alive", "still")
SHARES = ((0.0, 0.0), (0.05, 0.5), (0.10, 0.5), (0.15, 0.5), (0.20, 0.5), (0.30, 0.5), (0.15, 0.25), (0.15, 1.0))
SAMPLES, SAMPLE_DRAWS = 300, 2_000
NULL_SPREAD = 0.5
WORKERS = 4


def merged(record: dict, live: dict) -> dict:
    out = {}
    for code in (*fc.COINS, SIGNAL):
        points = {**dict(live.get(code, [])), **record["points"].get(code, {})}
        out[code] = {datetime.fromtimestamp(m, timezone.utc): p for m, p in sorted(points.items())
                     if FIRST_DAY - DAY <= datetime.fromtimestamp(m, lp.TEHRAN).date() <= LAST_DAY}
    return out


def closes_of(points: dict) -> dict:
    out: dict = {}
    for moment, price in points.items():
        local = moment.astimezone(lp.TEHRAN)
        if local.time() >= SETTLED:
            out[local.date()] = price
    return out


def marked(points: dict) -> dict:
    return {m: {"stamp": m.isoformat(), "price": p} for m, p in points.items()}


class Quotes:
    def __init__(self, points: dict):
        self.moments, self.prices = list(points), list(points.values())

    def at(self, moment: datetime) -> float | None:
        i = bisect_right(self.moments, moment) - 1
        return self.prices[i] if i >= 0 else None

    def between(self, start: datetime, end: datetime) -> list[float]:
        return self.prices[bisect_left(self.moments, start):bisect_right(self.moments, end)]


def alive(quotes: Quotes, stamp: str) -> bool:
    moment = datetime.fromisoformat(stamp)
    return len(set(quotes.between(moment - FROZEN_HOURS, moment))) > 1


def coin_day(prices: dict, coin: Quotes, signal: dict, quotes: Quotes, opened: date, day: date) -> dict:
    cutoff = lp.at(day, lp.CUTOFF)
    gaps = any(opened + DAY * n not in prices for n in range((day - opened).days))
    last = None if gaps else lp.last_change(prices, opened, day)
    if last is None or day not in prices:
        return {"failed": "previousClose"}
    start = lp.nearest(signal, lp.at(last, lp.CLOSE), cutoff)
    end = lp.nearest(signal, cutoff, cutoff)
    if start is None:
        return {"failed": "start"}
    if end is None:
        return {"failed": "end"}
    if not alive(quotes, start["stamp"]):
        return {"failed": "alive"}
    if coin.at(cutoff) != prices[last]:
        return {"failed": "still"}
    return {"failed": None, "last": last, "start": start, "end": end, "basis": prices[last], "actual": prices[day]}


def candidates(points: dict) -> tuple[dict, list[date], list[date]]:
    closes = {code: closes_of(points[code]) for code in fc.COINS}
    opened = nd.open_days(closes)
    weekdays = sorted({d for prices in closes.values() for d in prices if d.weekday() != fc.FRIDAY and d >= FIRST_DAY})
    return closes, opened, weekdays


def days_of(points: dict) -> list[dict]:
    closes, opened, weekdays = candidates(points)
    signal, quotes = marked(points[SIGNAL]), Quotes(points[SIGNAL])
    coins, out = {code: Quotes(points[code]) for code in fc.COINS}, []
    for day in weekdays:
        i = bisect_left(opened, day) - 1
        if i >= 0:
            found = {c: coin_day(closes[c], coins[c], signal, quotes, opened[i], day) for c in fc.COINS}
            out.append({"day": day, "previous": opened[i], "open": day in set(opened), "coins": found})
    return out


def spacing(points: dict) -> dict:
    by_month: dict = {}
    moments = list(points)
    for before, after in zip(moments, moments[1:]):
        by_month.setdefault(after.strftime("%Y-%m"), []).append((after - before).total_seconds() / 60)
    return {month: {"points": len(gaps), "median": median(gaps), "p90": fc.quantile(sorted(gaps), 0.9)}
            for month, gaps in by_month.items()}


def funnel(days: list[dict], code: str | None = None) -> dict:
    results = [found["failed"] for day in days for c, found in day["coins"].items() if code in (None, c)]
    lost = Counter(r for r in results if r)
    return {"coinDays": len(results), "usable": sum(r is None for r in results), **{s: lost[s] for s in STEPS}}


def usable_days(days: list[dict]) -> list[date]:
    return [d["day"] for d in days if any(found["failed"] is None for found in d["coins"].values())]


def counts(points: dict) -> dict:
    days = days_of(points)
    opened, quiet = [d for d in days if d["open"]], [d for d in days if not d["open"]]
    months = sorted({d["day"].strftime("%Y-%m") for d in days})
    usable = usable_days(opened)
    return {"openDays": len(opened), "usableDays": len(usable), "quietWeekdays": len(quiet),
            "usableQuietDays": len(usable_days(quiet)), "weeks": len({ch.week_of(d) for d in usable}),
            "afterClosure": sum((d["day"] - d["previous"]).days > 1 for d in opened if d["day"] in set(usable)),
            "byMonth": {m: {"open": len(found := [d for d in opened if d["day"].strftime("%Y-%m") == m]),
                            "usableDays": len(usable_days(found)), **funnel(found)} for m in months},
            "byCoin": {c: funnel(opened, c) for c in fc.COINS},
            "coinsPerUsableDay": Counter(sum(f["failed"] is None for f in d["coins"].values()) for d in opened),
            "signalSpacing": spacing(points[SIGNAL]), "coinSpacing": spacing(points[fc.COINS[0]])}


def drawn_gains(weeks: list[tuple[float, float]], draws: int, seed: int = DRAW_SEED) -> list[float]:
    totals = [(0.0, 0.0)]
    for flat, made in weeks:
        totals.append((totals[-1][0] + flat, totals[-1][1] + made))
    n, rng, out = len(weeks), random.Random(seed), []
    size = min(BLOCK_WEEKS, n)
    for _ in range(draws):
        flat, made, left = 0.0, 0.0, n
        while left:
            start, take = rng.randrange(n - size + 1), min(size, left)
            flat += totals[start + take][0] - totals[start][0]
            made += totals[start + take][1] - totals[start][1]
            left -= take
        if flat:
            out.append(1 - made / flat)
    return sorted(out)


def lower_end(draws: list[float], level: float) -> float:
    return fc.quantile(draws, (1 - level) / 2)


def coin_errors(found: dict, slope: float) -> tuple[float, float] | None:
    moved = math.log(found["end"]["price"] / found["start"]["price"])
    local = math.log(found["actual"] / found["basis"])
    if max(abs(moved), abs(local)) > lp.MAX_MOVE:
        return None
    return abs(local), abs(local - slope * moved)


def day_errors(days: list[dict], slope: float = lp.SLOPE, wanted=lambda found: True, codes=fc.COINS) -> dict:
    out = {}
    for day in days:
        used = [day["coins"][c] for c in codes if day["coins"][c]["failed"] is None and wanted(day["coins"][c])]
        errors = [pair for found in used if (pair := coin_errors(found, slope)) is not None]
        if errors:
            out[day["day"]] = tuple(fmean(side) for side in zip(*errors))
    return out


def summary(errors: dict) -> dict:
    weeks: dict = {}
    for day in sorted(errors):
        flat, made = weeks.get(ch.week_of(day), (0.0, 0.0))
        weeks[ch.week_of(day)] = (flat + errors[day][0], made + errors[day][1])
    flat, made = (sum(side) for side in zip(*weeks.values())) if weeks else (0.0, 0.0)
    if not flat:
        return {"days": len(errors), "gain": None}
    draws = drawn_gains(list(weeks.values()), DRAWS)
    return {"days": len(errors), "weeks": len(weeks), "first": min(errors).isoformat(), "last": max(errors).isoformat(),
            "gain": 1 - made / flat, "noChangeError": flat / len(errors), "forecastError": made / len(errors),
            **{name: [lower_end(draws, level), fc.quantile(draws, (1 + level) / 2)]
               for name, level in (("strict", STRICT), ("usual", USUAL))}}


def punctual(found: dict) -> bool:
    return max(abs(found[end]["minutesOff"]) for end in ("start", "end")) <= CLOSE_BY


def verdict(main_part: dict, with_quiet: dict, near: dict) -> dict:
    legs = {"main": main_part["strict"][0] > 0, "withQuietDays": with_quiet["usual"][0] > 0,
            "punctual": (near["gain"] or 0) > 0}
    result = "pass" if all(legs.values()) else "fail: not robust" if legs["main"] else "fail"
    return {"legs": legs, "result": result, "passes": all(legs.values())}


def readings(opened: list[dict]) -> dict:
    parts = {"afterClosure": lambda d: (d["day"] - d["previous"]).days > 1,
             "ordinary": lambda d: (d["day"] - d["previous"]).days == 1,
             "recorded": lambda d: d["day"] < PUBLISHED_FROM, "published": lambda d: d["day"] >= PUBLISHED_FROM}
    return {**{name: summary(day_errors([d for d in opened if keep(d)])) for name, keep in parts.items()},
            "byCoin": {c: summary(day_errors(opened, codes=(c,))) for c in fc.COINS},
            "slopeOne": summary(day_errors(opened, slope=1.0))}


def decide(points: dict) -> dict:
    days = days_of(points)
    opened = [d for d in days if d["open"]]
    errors = day_errors(opened)
    if len(errors) < MIN_DAYS:
        return {"days": len(errors), "result": "stopped: too few days"}
    parts = {"main": summary(errors), "withQuietDays": summary(day_errors(days)),
             "punctual": summary(day_errors(opened, wanted=punctual))}
    return {**parts, "verdict": verdict(parts["main"], parts["withQuietDays"], parts["punctual"]),
            "readings": readings(opened)}


def rehearse(points: dict) -> dict:
    rng, level, made = random.Random(DRAW_SEED), 0.0, {}
    for moment in points[SIGNAL]:
        level += rng.gauss(0, 0.002)
        made[moment] = math.exp(level)
    decide({**points, SIGNAL: made})
    return {}


def fat(rng: random.Random, freedom: int = 4) -> float:
    return rng.gauss(0, 1) / math.sqrt(rng.gammavariate(freedom / 2, 2) / freedom) / math.sqrt(freedom / (freedom - 2))


def sample(job: tuple) -> tuple[float, bool, bool]:
    share, slope, per_week, seed = job
    rng, mood, weeks = random.Random(seed), 0.0, []
    spread = math.sqrt(share) / slope if slope else NULL_SPREAD
    for size in per_week:
        flat = made = 0.0
        for _ in range(size):
            mood = 0.9 * mood + rng.gauss(0, 0.2)
            moved = spread * math.exp(mood) * fat(rng)
            local = slope * moved + math.sqrt(1 - share) * math.exp(mood) * fat(rng)
            flat += abs(local)
            made += abs(local - lp.SLOPE * moved)
        weeks.append((flat, made))
    draws = drawn_gains(weeks, SAMPLE_DRAWS, seed)
    gain = 1 - sum(m for _, m in weeks) / sum(f for f, _ in weeks)
    return gain, lower_end(draws, STRICT) > 0, lower_end(draws, USUAL) > 0


def power(days: list[date]) -> list[dict]:
    per_week, out = list(Counter(ch.week_of(d) for d in days).values()), []
    with Pool(WORKERS) as pool:
        for share, slope in SHARES:
            found = pool.map(sample, [(share, slope, per_week, seed) for seed in range(SAMPLES)], chunksize=10)
            gains, strict, usual = zip(*found)
            out.append({"explained": share, "trueSlope": slope, "meanGain": fmean(gains), "passes": fmean(strict),
                        "above95": fmean(usual)})
    return out


def load(env) -> dict:
    read = ch.reader(env)

    def published(code: str) -> list:
        found: dict = {}
        for ref in ch.SNAPSHOTS:
            found |= ch.samples(read(ref, f"v1/intraday/{code}"))
        return sorted(found.items())

    with ThreadPoolExecutor(2) as pool:
        record = pool.submit(saved_record.load, env["GITHUB_REPOSITORY"])
        live = {code: published(code) for code in (*fc.COINS, SIGNAL)}
        return merged(record.result(), live)


def count(points: dict) -> dict:
    found = counts(points)
    days = usable_days([d for d in days_of(points) if d["open"]])
    return {**found, "power": power(days) if days else None}


COMMANDS = {"count": count, "rehearse": rehearse, "run": decide}


def main(argv=None, env=None, log=print, read=load) -> int:
    command = (sys.argv[1:] if argv is None else argv)[0]
    env, started, code = os.environ if env is None else env, time.monotonic(), 0
    try:
        body = COMMANDS[command](read(env))
    except (Exception, SystemExit) as e:
        log(f"record: failed ({type(e).__name__})")
        body, code = {"failed": traceback.format_exc()}, 1
    sealed = ch.seal(body, env, Path(".study-out") / command) if body else 0
    log(f"record: {command} sealed {sealed} seconds {time.monotonic() - started:.0f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
