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
import live_ranges as lr
import saved_record

fc, nd, DAY = lp.fc, lp.nd, lp.DAY
SIGNAL = lp.SIGNAL
FIRST_DAY, LAST_DAY = date(2025, 10, 20), date(2026, 12, 23)
SETTLED = clock(20, 0)
FROZEN_HOURS = timedelta(hours=8)
COINS_STILL = timedelta(hours=3)
VIEWS_FROM = date(2026, 11, 9)
READERS = 8
MIN_DAYS = 120
BLOCK_WEEKS = 2
DRAWS, DRAW_SEED = 10_000, 20261225
STRICT, USUAL = 0.993, 0.95
CLOSE_BY = 45
USABLE_OPEN, USABLE_QUIET = 141, 23
RUN_ARTIFACT = "record-study-run"
PUBLISHED_FROM = date(2026, 11, 1)
STEPS = ("previousClose", "start", "end", "alive", "still")
SHARES = ((0.0, 0.0), (0.05, 0.5), (0.10, 0.5), (0.15, 0.5), (0.20, 0.5), (0.30, 0.5), (0.15, 0.25), (0.15, 1.0))
SAMPLES, SAMPLE_DRAWS = 300, 2_000
NULL_SPREAD = 0.5
WORKERS = 4


class Unscored(Exception):
    pass


class Series:
    def __init__(self, points: dict, saved: dict):
        rows = sorted(points.items())
        self.moments, self.prices = [m for m, _ in rows], [p for _, p in rows]
        self.saved = [saved.get(m) for m in self.moments]

    def known(self, start: datetime, cutoff: datetime, stamp_only: bool) -> dict:
        chosen = range(bisect_left(self.moments, start), bisect_right(self.moments, cutoff))
        return {self.moments[i]: self.prices[i] for i in chosen
                if stamp_only or (self.saved[i] is not None and self.saved[i] <= cutoff)}


def utc(moment: float) -> datetime:
    return datetime.fromtimestamp(moment, timezone.utc)


def merged(record: dict, live: dict, seen: dict) -> dict:
    out = {}
    for code in (*fc.COINS, SIGNAL):
        points = {**dict(live.get(code, [])), **record["points"].get(code, {})}
        kept = {utc(m): p for m, p in sorted(points.items())
                if FIRST_DAY - DAY <= utc(m).astimezone(lp.TEHRAN).date() <= LAST_DAY}
        saved = {utc(m): t for m, t in seen.get(code, {}).items()}
        out[code] = Series(kept, saved | {utc(m): utc(t) for m, t in record["saved"].get(code, {}).items()})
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


def alive(signal: dict, stamp: str) -> bool:
    moment = datetime.fromisoformat(stamp)
    return len({p for m, p in signal.items() if moment - FROZEN_HOURS <= m <= moment}) > 1


def coin_day(coin: dict, signal: dict, actual: float | None, opened: date, day: date) -> dict:
    cutoff, prices = lp.at(day, lp.CUTOFF), closes_of(coin)
    gaps = any(opened + DAY * n not in prices for n in range((day - opened).days))
    last = None if gaps else lp.last_change(prices, opened, day)
    if last is None or actual is None:
        return {"failed": "previousClose"}
    start = lp.nearest(marked(signal), lp.at(last, lp.CLOSE), cutoff)
    end = lp.nearest(marked(signal), cutoff, cutoff)
    if start is None:
        return {"failed": "start"}
    if end is None:
        return {"failed": "end"}
    if not alive(signal, start["stamp"]):
        return {"failed": "alive"}
    if list(coin.values())[-1] != prices[last]:
        return {"failed": "still"}
    return {"failed": None, "last": last, "start": start, "end": end, "basis": prices[last], "actual": actual}


def coins_stood_still(coins: list[dict], opened: date) -> bool:
    evening = lp.at(opened, lp.CLOSE)
    return all(len({p for m, p in coin.items() if evening - COINS_STILL <= m <= evening}) <= 1 for coin in coins)


def days_of(series: dict, stamp_only: bool = False) -> list[dict]:
    closes = {c: closes_of(dict(zip(series[c].moments, series[c].prices))) for c in fc.COINS}
    opened, out = nd.open_days(closes), []
    for day in sorted({d for prices in closes.values() for d in prices if d.weekday() != fc.FRIDAY and d >= FIRST_DAY}):
        i = bisect_left(opened, day) - 1
        if i < 0:
            continue
        window = lp.at(opened[i], clock(0, 0)) - FROZEN_HOURS, lp.at(day, lp.CUTOFF)
        known = {code: series[code].known(*window, stamp_only) for code in (*fc.COINS, SIGNAL)}
        found = {c: coin_day(known[c], known[SIGNAL], closes[c].get(day), opened[i], day) for c in fc.COINS}
        out.append({"day": day, "previous": opened[i], "open": day in set(opened), "coins": found,
                    "stoodStill": coins_stood_still([known[c] for c in fc.COINS], opened[i])})
    return out


def spacing(moments: list[datetime]) -> dict:
    by_month: dict = {}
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


def end_age(days: list[dict]) -> dict:
    ages = sorted(-next(f["end"]["minutesOff"] for f in d["coins"].values() if f["failed"] is None) for d in days)
    return {"median": median(ages), "p90": fc.quantile(ages, 0.9), "within45": sum(a <= CLOSE_BY for a in ages)}


def counts(series: dict, stamp_only: bool = False) -> dict:
    days = days_of(series, stamp_only)
    opened, quiet = [d for d in days if d["open"]], [d for d in days if not d["open"]]
    months = sorted({d["day"].strftime("%Y-%m") for d in days})
    usable = set(usable_days(opened))
    used = [d for d in opened if d["day"] in usable]
    return {"openDays": len(opened), "usableDays": len(usable), "quietWeekdays": len(quiet),
            "usableQuietDays": len(usable_days(quiet)), "weeks": len({ch.week_of(d) for d in usable}),
            "afterClosure": sum((d["day"] - d["previous"]).days > 1 for d in used),
            "coinsStoodStill": sum(d["stoodStill"] for d in used), "endAgeMinutes": end_age(used) if used else None,
            "byMonth": {m: {"open": len(found := [d for d in opened if d["day"].strftime("%Y-%m") == m]),
                            "usableDays": len(usable_days(found)), **funnel(found)} for m in months},
            "byCoin": {c: funnel(opened, c) for c in fc.COINS},
            "coinsPerUsableDay": Counter(sum(f["failed"] is None for f in d["coins"].values()) for d in used),
            "signalSpacing": spacing(series[SIGNAL].moments)}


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


def day_moves(day: dict) -> tuple[float, float]:
    used = [f for f in day["coins"].values() if f["failed"] is None]
    return (fmean(math.log(f["end"]["price"] / f["start"]["price"]) for f in used),
            fmean(math.log(f["actual"] / f["basis"]) for f in used))


def without_dips(opened: list[dict]) -> list[dict]:
    usable = set(usable_days(opened))
    days = [d for d in opened if d["day"] in usable]
    moves, dips = [day_moves(d) for d in days], set()
    for i in range(len(days) - 1):
        if max(moves[i]) < 0 < min(moves[i + 1]):
            dips |= {i, i + 1}
    return [d for i, d in enumerate(days) if i not in dips]


def punctual(found: dict) -> bool:
    return max(abs(found[end]["minutesOff"]) for end in ("start", "end")) <= CLOSE_BY


def verdict(main_part: dict, with_quiet: dict, near: dict) -> dict:
    legs = {"main": main_part["strict"][0] > 0, "withQuietDays": with_quiet["usual"][0] > 0,
            "punctual": (near["gain"] or 0) > 0}
    result = "pass" if all(legs.values()) else "fail: not robust" if legs["main"] else "fail"
    return {"legs": legs, "result": result, "passes": all(legs.values())}


def readings(opened: list[dict], stamp_only: list[dict]) -> dict:
    parts = {"afterClosure": lambda d: (d["day"] - d["previous"]).days > 1,
             "ordinary": lambda d: (d["day"] - d["previous"]).days == 1,
             "recorded": lambda d: d["day"] < PUBLISHED_FROM, "published": lambda d: d["day"] >= PUBLISHED_FROM,
             "coinsStoodStill": lambda d: d["stoodStill"], "coinsMoved": lambda d: not d["stoodStill"]}
    return {**{name: summary(day_errors([d for d in opened if keep(d)])) for name, keep in parts.items()},
            "byCoin": {c: summary(day_errors(opened, codes=(c,))) for c in fc.COINS},
            "slopeOne": summary(day_errors(opened, slope=1.0)), "stampOnly": summary(day_errors(stamp_only)),
            "withoutDips": summary(day_errors(without_dips(opened)))}


def decide(series: dict) -> dict:
    days = days_of(series)
    opened = [d for d in days if d["open"]]
    errors = day_errors(opened)
    if len(errors) < MIN_DAYS:
        raise Unscored("too few days")
    parts = {"main": summary(errors), "withQuietDays": summary(day_errors(days)),
             "punctual": summary(day_errors(opened, wanted=punctual))}
    return {**parts, "verdict": verdict(parts["main"], parts["withQuietDays"], parts["punctual"]),
            "readings": readings(opened, [d for d in days_of(series, stamp_only=True) if d["open"]])}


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


def pushes(hub) -> list[tuple[datetime, str]]:
    out, url, params = [], "/activity", {"ref": "refs/heads/gh-pages", "time_period": "quarter", "per_page": 100}
    while url:
        reply = hub.get(url, **params)
        out += [(lp.moment(item["timestamp"]), item["after"]) for item in reply.json()]
        url, params = reply.links.get("next", {}).get("url"), {}
        if out and out[-1][0] < lp.at(VIEWS_FROM, clock(0, 0)):
            break
    return sorted(out)


def morning_views(found: list[tuple[datetime, str]]) -> list[tuple[datetime, str]]:
    out, moments, day = [], [m for m, _ in found], VIEWS_FROM
    while day <= LAST_DAY:
        cutoff = lp.at(day, lp.CUTOFF)
        i = bisect_right(moments, cutoff) - 1
        if i >= 0 and cutoff - moments[i] <= DAY:
            out.append(found[i])
        day += DAY
    return out


def first_seen(views: list[tuple[datetime, str]], read) -> dict:
    jobs = [(moment, ref, code) for moment, ref in views for code in (*fc.COINS, SIGNAL)]
    seen: dict = {}
    with ThreadPoolExecutor(READERS) as pool:
        docs = pool.map(lambda job: ch.samples(read(job[1], f"v1/intraday/{job[2]}")), jobs)
        for (moment, _, code), points in zip(jobs, docs):
            for stamp in points:
                seen.setdefault(code, {}).setdefault(stamp, moment)
    return seen


def load(env) -> dict:
    read = ch.reader(env)

    def published(code: str) -> list:
        found: dict = {}
        for ref in ch.SNAPSHOTS:
            found |= ch.samples(read(ref, f"v1/intraday/{code}"))
        return sorted(found.items())

    with ThreadPoolExecutor(2) as pool:
        record = pool.submit(saved_record.load, env["GITHUB_REPOSITORY"])
        seen = first_seen(morning_views(pushes(lr.GitHub(env))), read)
        live = {code: published(code) for code in (*fc.COINS, SIGNAL)}
        return merged(record.result(), live, seen)


def count(series: dict) -> dict:
    days = usable_days([d for d in days_of(series) if d["open"]])
    stamped = counts(series, stamp_only=True)
    return {**counts(series), "stampOnly": {k: stamped[k] for k in ("usableDays", "endAgeMinutes")},
            "power": power(days) if days else None}


def expect_recount(series: dict) -> None:
    days = days_of(series)
    found = tuple(len(usable_days([d for d in days if d["open"] is kind])) for kind in (True, False))
    if found != (USABLE_OPEN, USABLE_QUIET):
        raise Unscored(f"usable days {found}")


def expect_first_run(hub) -> None:
    if hub.get("/actions/artifacts", name=RUN_ARTIFACT, per_page=1).json()["total_count"] != 0:
        raise Unscored("an earlier result exists")


def run(series: dict) -> dict:
    expect_recount(series)
    return decide(series)


def rehearse(series: dict) -> dict:
    expect_recount(series)
    rng, level, made = random.Random(DRAW_SEED), 0.0, []
    for _ in series[SIGNAL].moments:
        level += rng.gauss(0, 0.002)
        made.append(math.exp(level))
    signal = Series(dict(zip(series[SIGNAL].moments, made)), dict(zip(series[SIGNAL].moments, series[SIGNAL].saved)))
    decide({**series, SIGNAL: signal})
    return {}


COMMANDS = {"count": count, "rehearse": rehearse, "run": run}


def main(argv=None, env=None, log=print, read=load, hub=lr.GitHub) -> int:
    command = (sys.argv[1:] if argv is None else argv)[0]
    env, started, code = os.environ if env is None else env, time.monotonic(), 0
    try:
        if command != "count":
            expect_first_run(hub(env))
        body = COMMANDS[command](read(env))
    except (Exception, SystemExit) as e:
        log(f"record: failed ({type(e).__name__})")
        body, code = {"failed": traceback.format_exc()}, 1
    sealed = ch.seal(body, env, Path(".study-out") / command) if body else 0
    log(f"record: {command} sealed {sealed} seconds {time.monotonic() - started:.0f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
