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
from bisect import bisect_left, insort
from collections import Counter, deque
from datetime import date, timedelta
from multiprocessing import Pool
from pathlib import Path
from statistics import fmean

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import next_day_range as nd

fc = nd.fc
OWNER_KEY, STUDY_KEY = "GHEYMAT_OWNER_PUBKEY", "STUDY_PUBKEY"
RUN_ARTIFACT = "closure-range-run"
INPUT_HASH = "5ca1d2b68abbc529e0bcd1d050174f0bf79b220be7d0635f15af11d2320341d6"
SHRINK_DAYS = 20
LOOKBACK = timedelta(days=fc.LOOKBACK_DAYS)
CLOSURE_COVERAGE, ORDINARY_COVERAGE, ORDINARY_RECENT = (0.75, 0.85), (0.78, 0.82), (0.75, 0.85)
NAMES = ("closure", "plain")
PLAIN_DAYS, DECIDING_FRIDAYS = 3542, (493, 42)
SAMPLES, SAMPLE_DRAWS, SAMPLE_CODES = 200, 500, 12
POWER_SECONDS = 150
SHARED = 0.6
EFFECTS = (0.0, 0.8, 1.2, 1.6, 2.0)


class Unscored(Exception):
    pass


class Learner:
    def __init__(self, active: bool):
        self.active, self.seen = active, []

    def add(self, day: date, values: list[float]) -> None:
        if values:
            self.seen.append((day, values))

    def value(self, basis: date) -> float:
        known = [values for day, values in self.seen if basis - LOOKBACK <= day <= basis] if self.active else []
        if not known:
            return 0.0
        weighted = sorted((v, 1 / len(values)) for values in known for v in values)
        reached, found = 0.0, weighted[-1][0]
        for value, weight in weighted:
            reached += weight
            if reached >= fc.BAND * len(known) - 1e-9:
                found = value
                break
        return max(0.0, found) * len(known) / (len(known) + SHRINK_DAYS)


class Memory:
    def __init__(self, prices: dict, days: list[date]):
        points, self.breaks = nd.same_unit([(d, prices[d]) for d in days if d in prices])
        self.prices = dict(points)
        moves = [math.log(b / a) for (_, a), (_, b) in zip(points, points[1:])][:fc.EWMA_SEED_RETURNS]
        self.variance = sum(r * r for r in moves) / len(moves) if moves else fc.MIN_SIGMA ** 2
        self.last, self.kept, self.ordered, self.still = None, deque(), [], 0

    @property
    def sigma(self) -> float:
        return max(math.sqrt(self.variance), fc.MIN_SIGMA)

    def move_to(self, day: date) -> float:
        return math.log(self.prices[day] / self.prices[self.last])

    def learn(self, day: date, factor: float, adjacent: bool) -> None:
        moved = self.move_to(day) / factor
        if adjacent and day not in self.breaks:
            size = moved / self.sigma
            self.kept.append((self.last, size, moved == 0))
            insort(self.ordered, size)
            self.still += moved == 0
        self.variance = fc.EWMA_LAMBDA * self.variance + (1 - fc.EWMA_LAMBDA) * moved * moved

    def band(self, day: date) -> tuple[float, float] | None:
        while self.kept and self.kept[0][0] < day - LOOKBACK:
            _, size, still = self.kept.popleft()
            del self.ordered[bisect_left(self.ordered, size)]
            self.still -= still
        if len(self.ordered) < fc.MIN_RETURNS_FOR_BAND or self.still >= nd.MAX_REPEATS * len(self.ordered):
            return None
        return tuple(fc.quantile(self.ordered, q) * self.sigma for q in (fc.Q_LOW, fc.Q_HIGH))


def needed(moved: float, band: tuple[float, float], closed: int) -> float | None:
    low, high = band
    if not low < 0 < high:
        return None
    return ((moved / (high if moved > 0 else low)) ** 2 - 1) / closed


class Clock:
    def __init__(self, days: list[date]):
        self.order = {day: i for i, day in enumerate(days)}

    def closed(self, start: date | None, day: date) -> int:
        return (day - start).days - (self.order[day] - self.order[start]) if start else 0


def crosses_closure(memories: dict, clock: Clock, day: date) -> bool:
    return any(day in m.prices and clock.closed(m.last, day) for m in memories.values())


def row_of(code: str, memory: Memory, band, day: date, closed: int, extra: float) -> dict:
    wide = math.sqrt(1 + extra * closed)
    return {"code": code, "day": day, "moved": memory.move_to(day), "closed": closed,
            "band": tuple(end * wide for end in band)}


def walk(closes: dict, days: list[date], active: bool) -> tuple[dict, dict]:
    memories = {code: Memory(prices, days) for code, prices in closes.items()}
    clock, learner = Clock(days), Learner(active)
    bands, rows, learned = {}, {}, {}
    for previous, day in zip([None, *days], days):
        gap = clock.closed(previous, day)
        extra = learner.value(previous) if previous and crosses_closure(memories, clock, day) else 0.0
        trading = {code: m for code, m in memories.items() if day in m.prices}
        today = {code: row_of(code, m, bands[code], day, gap, extra) for code, m in trading.items()
                 if bands.get(code) and day not in m.breaks}
        rows |= {(code, day): row for code, row in today.items()}
        if gap:
            learned[day] = extra
            learner.add(day, [v for code, r in today.items() if (v := needed(r["moved"], bands[code], gap)) is not None])
        for memory in trading.values():
            if memory.last:
                memory.learn(day, math.sqrt(1 + extra * clock.closed(memory.last, day)), memory.last == previous)
            memory.last = day
        bands = {code: memory.band(day) for code, memory in trading.items()}
    return rows, learned


def both(closes: dict, days: list[date]) -> tuple[list[dict], dict]:
    found, learned = walk(closes, days, True)
    plain, _ = walk(closes, days, False)
    if found.keys() != plain.keys():
        raise Unscored("rows differ")
    return [{**row, "bands": {"closure": row["band"], "plain": plain[key]["band"]}} for key, row in found.items()], learned


def measure(rows: list[dict]) -> dict:
    if not rows:
        return {"days": 0}
    by_day: dict = {}
    for row in rows:
        by_day.setdefault(row["day"], []).append([v for name in NAMES for v in nd.loss(row, name)])
    days = {day: [fmean(column) for column in zip(*by_day[day])] for day in sorted(by_day)}
    means = [fmean(column) for column in zip(*days.values())]
    gains = [1 - d[0] / d[3] for d in nd.resampled(days)]
    return {"days": len(days), "codeDays": len(rows), "first": min(days).isoformat(), "last": max(days).isoformat(),
            "coverage": means[1], "plainCoverage": means[4], "widthRatio": means[2] / means[5],
            "gain": 1 - means[0] / means[3], "interval95": nd.interval(gains, 0.025),
            "interval99": nd.interval(gains, 0.005)}


def inside(value: float, limits: tuple[float, float]) -> bool:
    return limits[0] <= value <= limits[1]


def friday_only(row: dict) -> bool:
    return row["closed"] == 1 and row["day"].weekday() == nd.SATURDAY


def ordinary(row: dict) -> bool:
    return row["closed"] == 0


def verdict(parts: dict) -> dict:
    legs = {"closureEarlier": inside(parts["closureEarlier"]["coverage"], CLOSURE_COVERAGE),
            "closureRecent": inside(parts["closureRecent"]["coverage"], CLOSURE_COVERAGE),
            "ordinaryEarlier": inside(parts["ordinaryEarlier"]["coverage"], ORDINARY_COVERAGE),
            "ordinaryRecent": inside(parts["ordinaryRecent"]["coverage"], ORDINARY_RECENT),
            "notWorse": parts["deciding"]["interval95"][1] >= 0,
            "closureGain": parts["closureEarlier"]["interval99"][0] > 0}
    return {"legs": legs, "passes": all(legs.values())}


def periods(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    edge = sorted({nd.week_of(r["day"]) for r in rows})[-nd.LAST_WEEKS]
    return [r for r in rows if nd.week_of(r["day"]) < edge], [r for r in rows if nd.week_of(r["day"]) >= edge]


def decide(rows: list[dict]) -> dict:
    earlier, recent = periods(rows)
    parts = {"deciding": measure([r for r in rows if friday_only(r) or ordinary(r)]),
             "closureEarlier": measure(list(filter(friday_only, earlier))),
             "closureRecent": measure(list(filter(friday_only, recent))),
             "ordinaryEarlier": measure(list(filter(ordinary, earlier))),
             "ordinaryRecent": measure(list(filter(ordinary, recent)))}
    return {**parts, "verdict": verdict(parts)}


def readings(rows: list[dict], learned: dict) -> dict:
    earlier, recent = periods(rows)
    picks = {"saturdays": lambda r: r["day"].weekday() == nd.SATURDAY,
             "otherClosures": lambda r: r["closed"] and not friday_only(r),
             "longer": lambda r: r["closed"] > 1,
             "coinsAfterClosure": lambda r: r["closed"] and r["code"] in fc.COINS,
             "currenciesAfterClosure": lambda r: r["closed"] and r["code"] not in fc.COINS}
    yearly = {day.year: value for day, value in learned.items()}
    return {"whole": measure(rows), "learnedAtYearEnd": yearly,
            **{name: {"earlier": measure([r for r in earlier if pick(r)]),
                      "recent": measure([r for r in recent if pick(r)])} for name, pick in picks.items()}}


def fat(rng: random.Random) -> float:
    return rng.gauss(0, 1) / math.sqrt(rng.gammavariate(2, 2) / 4) / math.sqrt(2)


def market(days: list[date], effect: float, seed: int, codes: list[str]) -> dict:
    rng, mood, level = random.Random(seed), 0.0, dict.fromkeys(codes, 1e6)
    out: dict = {code: {} for code in codes}
    for before, day in zip([days[0], *days], days):
        mood = 0.95 * mood + rng.gauss(0, 0.12)
        size = 0.01 * math.exp(mood) * math.sqrt(1 + effect * max(0, (day - before).days - 1))
        shared = fat(rng)
        for code in codes:
            level[code] *= math.exp(size * (math.sqrt(SHARED) * shared + math.sqrt(1 - SHARED) * fat(rng)))
            out[code][day] = level[code]
    return out


def sample(job: tuple) -> dict:
    days, effect, seed = job
    nd.DRAWS = SAMPLE_DRAWS
    codes = [f"m{n}" for n in range(SAMPLE_CODES)]
    rows, _ = both(market(days, effect, seed, codes), days)
    out = decide(rows)
    return {"effect": effect, **out["verdict"]["legs"], "passes": out["verdict"]["passes"],
            "fridaysEarlier": out["closureEarlier"]["days"], "fridaysRecent": out["closureRecent"]["days"],
            "gain": out["closureEarlier"]["gain"], "plain": out["closureEarlier"]["plainCoverage"]}


def power(codes: dict) -> dict:
    _, days = prepared(codes)
    jobs = [(days, effect, seed) for seed in range(SAMPLES) for effect in EFFECTS]
    found, started = {effect: [] for effect in EFFECTS}, time.monotonic()
    with Pool(nd.WORKERS) as pool:
        for result in pool.imap_unordered(sample, jobs):
            found[result["effect"]].append(result)
            if time.monotonic() - started > POWER_SECONDS:
                break
    return {"power": [{**{name: fmean(r[name] for r in results) for name in results[0]}, "samples": len(results)}
                      for results in found.values() if results]}


def hash_of(codes: dict) -> str:
    return hashlib.sha256(json.dumps(codes, sort_keys=True).encode("utf-8")).hexdigest()


def prepared(codes: dict) -> tuple[dict, list[date]]:
    closes = nd.closes_of(codes)
    return closes, nd.open_days(closes)


def count(codes: dict) -> dict:
    closes, days = prepared(codes)
    rows, _ = walk(closes, days, False)
    parts = {}
    for name, part in zip(("earlier", "recent"), periods(list(rows.values()))):
        by_day = {r["day"]: r for r in part}.values()
        parts[name] = {"byClosedDays": dict(sorted(Counter(r["closed"] for r in by_day).items())),
                       "fridayOnly": sum(map(friday_only, by_day))}
    scored = len({day for _, day in rows})
    return {"inputHash": hash_of(codes), "openDays": len(days), "scoredDays": scored,
            "sameDaysAsBefore": scored == PLAIN_DAYS, **parts}


def expect_counted_input(codes: dict) -> None:
    if hash_of(codes) != INPUT_HASH:
        raise Unscored("input changed")


def expect_counted_fridays(rows: list[dict]) -> None:
    if tuple(len({r["day"] for r in part if friday_only(r)}) for part in periods(rows)) != DECIDING_FRIDAYS:
        raise Unscored("deciding days changed")


def score(codes: dict, expect=expect_counted_fridays) -> dict:
    closes, days = prepared(codes)
    rows, learned = both(closes, days)
    expect(rows)
    return {**decide(rows), "readings": readings(rows, learned)}


def run(codes: dict) -> dict:
    expect_counted_input(codes)
    return score(codes)


def rehearse(codes: dict) -> dict:
    expect_counted_input(codes)
    expect_counted_fridays(list(walk(*prepared(codes), False)[0].values()))
    rng, made = random.Random(nd.DRAW_SEED), {}
    for code, prices in nd.closes_of(codes).items():
        level, last, series = 1e6, None, {}
        for day, price in prices.items():
            level *= math.exp(rng.gauss(0, 0.01)) if price != last else 1
            series[day.isoformat()], last = [None, level], price
        made[code] = series
    score(made, lambda rows: None)
    return {}


def expect_owner_key(env) -> None:
    if not nd.accuracy_report.valid_public_key((env.get(OWNER_KEY) or "").strip()):
        raise Unscored("no valid owner key")


def expect_first_run(env, http=requests) -> None:
    resp = http.get(f"https://api.github.com/repos/{env['GITHUB_REPOSITORY']}/actions/artifacts",
                    params={"name": RUN_ARTIFACT, "per_page": 1}, timeout=(5, 30),
                    headers={"Authorization": f"Bearer {env['GH_TOKEN']}", "Accept": "application/vnd.github+json"})
    resp.raise_for_status()
    if resp.json()["total_count"] != 0:
        raise Unscored("an earlier result exists")


def seal(body: dict, env, folder: Path) -> int:
    payload, sealed = json.dumps(body, default=str).encode("utf-8"), 0
    for name, side in ((OWNER_KEY, "owner"), (STUDY_KEY, "study")):
        key = (env.get(name) or "").strip()
        if nd.accuracy_report.valid_public_key(key):
            nd.accuracy_report._write_atomic(folder / side / "result.bin", nd.accuracy_report.encrypt_report(key, payload))
            sealed += 1
    return sealed


COMMANDS = {"count": count, "power": power, "rehearse": rehearse, "run": run}


def main(argv=None, env=None, log=print, first=expect_first_run) -> int:
    command, source = (sys.argv[1:] if argv is None else argv)[:2]
    env, started, code = os.environ if env is None else env, time.monotonic(), 0
    try:
        if command == "fetch":
            return nd.fetch(env, Path(source), log)
        if command == "run":
            expect_owner_key(env)
            first(env)
        body = COMMANDS[command](json.loads(Path(source).read_text(encoding="utf-8")))
    except (Exception, SystemExit) as e:
        log(f"study: failed ({type(e).__name__})")
        body, code = {"failed": traceback.format_exc()}, 1
    sealed = seal(body, env, Path(".study-out") / command) if body else 0
    log(f"study: {command} sealed {sealed} seconds {time.monotonic() - started:.0f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
