#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
import traceback
from bisect import bisect_right
from datetime import date, timedelta
from multiprocessing import Pool
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import gheymat_forecast as fc

HISTORY_END = date(2026, 12, 23)
FINAL_WEEKS = 52
FIRST_TRAIN_WEEKS = 156
REFIT_WEEKS = 52
WATCH_WEEKS = 52
PURGE_DAYS = 7
MIN_CLOSES = 520
LAGS = (1, 2, 3, 5, 10, 20, 60)
LONG = 60
BLOCK_WEEKS = 4
DRAWS = 4000
DRAW_SEED = 20261224
WORKERS = 4
PRIMARY = "usd"
METALS = ("gram", "mithqal", "ounce", "emami", "azadi", "half", "quarter", "gerami")
LEAD_METAL = "gram"
MODELS = {"mlp": 16, "linear": 0}
METHODS = ("default", "nochange", *MODELS)
WEEK = timedelta(days=fc.HORIZON_DAYS)
SLACK = timedelta(days=fc.TARGET_SLACK_DAYS)
MARKET_NEUTRAL = (0.0, 0.0, 0.0, 0.0)
MOVES_NEUTRAL = (0.0, 0.0, 0.0)


def fetch(env, out: Path, log) -> int:
    import accuracy_report
    import gheymat_ai
    import gheymat_seal
    with tempfile.TemporaryDirectory() as work:
        daily = accuracy_report.fetch_daily(env, work)
        if not isinstance(daily, dict) or not daily.get("codes"):
            log("study: history unavailable")
            return 1
        found = {code: gheymat_ai.points_from_series(series) for code, series in daily["codes"].items()}
        sealer = gheymat_seal.Sealer.from_env()
        for code in METALS:
            doc = gheymat_seal.load_published(Path(work) / "pages", f"v1/history/{code}", sealer)
            if code not in found and isinstance(doc, dict):
                found[code] = [{"date": p["date"], "price": p["price"]} for p in doc.get("points", [])]
    out.write_text(json.dumps(found), encoding="utf-8")
    log("study: history ready")
    return 0


def usable(points_by_code: dict) -> dict:
    closes = {code: [c for c in fc.clean_series(points) if c[0] <= HISTORY_END]
              for code, points in points_by_code.items()}
    return {code: rows for code, rows in sorted(closes.items()) if len(rows) >= MIN_CLOSES}


def moves_of(closes) -> dict:
    prices = [p for _, p in closes]
    sigma = fc.ewma_sigma(prices)
    return {day: tuple(math.log(prices[i] / prices[i - k]) / (sigma[i] * math.sqrt(k)) for k in (1, 5, 20))
            for i, (day, _) in enumerate(closes) if i >= 20}


def market_of(moves: dict) -> dict:
    by_day: dict = {}
    for code in sorted(moves):
        for day, values in moves[code].items():
            by_day.setdefault(day, []).append(values)
    out = {}
    for day, rows in by_day.items():
        means = [sum(column) / len(rows) for column in zip(*rows)]
        spread = math.sqrt(sum((r[1] - means[1]) ** 2 for r in rows) / len(rows))
        out[day] = (*means, spread)
    return out


def recent(days: list, values: dict, day: date, missing):
    i = bisect_right(days, day) - 1
    return values[days[i]] if i >= 0 and days[i] >= day - SLACK else missing


def own_features(prices, sigma, i) -> list[float]:
    now = sigma[i]
    rets = [math.log(prices[j] / prices[j - 1]) for j in range(i - LONG + 1, i + 1)]
    long_run = max(math.sqrt(sum(r * r for r in rets) / LONG), fc.MIN_SIGMA)
    return [*(math.log(prices[i] / prices[i - k]) / (now * math.sqrt(k)) for k in LAGS),
            math.log(now), math.log(now / long_run),
            sum(abs(r) for r in rets[-5:]) / (5 * long_run),
            sum(1 for r in rets[-20:] if abs(r) > 2 * long_run) / 20]


def calendar_features(day: date) -> list[float]:
    week = 2 * math.pi * day.weekday() / 7
    year = 2 * math.pi * day.timetuple().tm_yday / 365.25
    return [math.sin(week), math.cos(week), math.sin(year), math.cos(year)]


def nochange_band(returns, basis: date):
    sizes = sorted(abs(r) for b, t, r, _ in returns if t <= basis and b >= basis - timedelta(days=fc.LOOKBACK_DAYS))
    width = fc.quantile(sizes, fc.BAND)
    return -width, 0.0, width


def code_rows(job) -> list[dict]:
    code, closes, shared = job
    series = fc.Series(closes)
    returns = series.returns_for(None)
    days = {name: sorted(values) for name, values in shared.items()}
    rows = []
    for i, (day, price) in enumerate(closes):
        band = fc.method_band(series, day, fc.DEFAULT_METHOD) if i >= LONG else None
        if band is None:
            continue
        found = series.close_on_or_before(day + WEEK, day + WEEK - SLACK)
        if found is None or found[0] <= day:
            continue
        sigma = series.sigma[i]
        offset = [v / sigma for v in band]
        rows.append({
            "code": code, "basis": day, "target": found[0], "price": price, "actual": found[1], "sigma": sigma,
            "z": math.log(found[1] / price) / sigma, "offset": offset, "default": band,
            "x": [*own_features(series.prices, series.sigma, i), *offset,
                  *recent(days["market"], shared["market"], day, MARKET_NEUTRAL),
                  *recent(days["primary"], shared["primary"], day, MOVES_NEUTRAL)[1:],
                  *recent(days["metal"], shared["metal"], day, MOVES_NEUTRAL)[1:],
                  *calendar_features(day)]})
    by_day = {r["basis"]: r for r in rows}
    for anchor in anchor_days(closes[0][0]):
        basis = series.close_on_or_before(anchor, anchor - SLACK)
        if basis is not None and basis[0] in by_day:
            row = by_day[basis[0]]
            row["week"] = anchor
            row["nochange"] = nochange_band(returns, basis[0])
    return rows


def anchor_days(first: date) -> list[date]:
    out, day = [], HISTORY_END - WEEK
    while day > first:
        out.append(day)
        day -= WEEK
    return out[::-1]


def build_rows(closes_by_code: dict, mapper=map) -> list[dict]:
    moves = {code: moves_of(closes) for code, closes in closes_by_code.items()}
    shared = {"market": market_of(moves), "primary": moves.get(PRIMARY, {}), "metal": moves.get(LEAD_METAL, {})}
    jobs = [(code, closes, shared) for code, closes in closes_by_code.items()]
    return [row for rows in mapper(code_rows, jobs) for row in rows]


def before(rows: list[dict], start: date) -> list[dict]:
    cut = start - SLACK
    return [r for r in rows if r["target"] <= cut and r["basis"] + timedelta(days=PURGE_DAYS) <= cut]


def folds(rows: list[dict]) -> list[dict]:
    weeks = sorted({r["week"] for r in rows if "week" in r})
    out = []
    for i in range(FIRST_TRAIN_WEEKS, len(weeks), REFIT_WEEKS):
        block = set(weeks[i:i + REFIT_WEEKS])
        fit = before(rows, weeks[i])
        watch_start = weeks[i] - WATCH_WEEKS * WEEK
        out.append({"train": fit, "inner": before(fit, watch_start),
                    "watch": [r for r in fit if r["basis"] >= watch_start],
                    "test": [r for r in rows if r.get("week") in block]})
    return out


def arrays(rows: list[dict]):
    import numpy as np
    return tuple(np.array([r[k] for r in rows], dtype=float) for k in ("x", "offset", "z"))


def run_fold(job):
    import pooled_model
    parts, hidden = job
    bands, chosen = pooled_model.fit_predict(*parts, hidden)
    return bands.tolist(), chosen


def walk_forward(rows: list[dict], mapper=map) -> tuple[list[dict], dict]:
    plan = folds(rows)
    parts = [tuple(arrays(fold[k]) for k in ("train", "inner", "watch", "test")) for fold in plan]
    jobs = [(part, hidden) for hidden in MODELS.values() for part in parts]
    results = list(mapper(run_fold, jobs))
    epochs = {}
    for m, name in enumerate(MODELS):
        found = results[m * len(plan):(m + 1) * len(plan)]
        epochs[name] = [chosen for _, chosen in found]
        for fold, (bands, _) in zip(plan, found):
            for row, band in zip(fold["test"], bands):
                row[name] = [v * row["sigma"] for v in band]
    return [r for fold in plan for r in fold["test"]], epochs


def outcome(row: dict, method: str) -> dict:
    low, mid, high = (row["price"] * math.exp(v) for v in row[method])
    actual = row["actual"]
    return {"score": fc.interval_score(low, high, actual) / row["price"], "inside": low <= actual <= high,
            "below": actual < low, "error": abs(mid - actual) / actual}


def summary(results: list[dict]) -> dict:
    n = len(results)
    return {"score": sum(r["score"] for r in results) / n, "coverage": sum(r["inside"] for r in results) / n,
            "below": sum(r["below"] for r in results) / n, "medianError": median(r["error"] for r in results),
            "meanError": sum(r["error"] for r in results) / n}


def gain(weekly: list[tuple[float, float]]) -> dict:
    import numpy as np
    pairs = np.array(weekly)
    base, other = pairs.sum(axis=0)
    size = min(BLOCK_WEEKS, len(pairs))
    rng = np.random.default_rng(DRAW_SEED)
    starts = rng.integers(0, len(pairs) - size + 1, (DRAWS, math.ceil(len(pairs) / size)))
    picks = (starts[:, :, None] + np.arange(size)).reshape(DRAWS, -1)
    totals = pairs[picks].sum(axis=1)
    low, high = np.quantile(1 - totals[:, 1] / totals[:, 0], (0.025, 0.975))
    return {"gain": float(1 - other / base), "low": float(low), "high": float(high)}


def compare(rows: list[dict], method: str, reference: str, key: str) -> dict:
    weekly: dict = {}
    for row in rows:
        slot = weekly.setdefault(row["week"], [0.0, 0.0])
        slot[0] += outcome(row, reference)[key]
        slot[1] += outcome(row, method)[key]
    return gain([tuple(weekly[w]) for w in sorted(weekly)])


def measure(rows: list[dict]) -> dict:
    out = {"rows": len(rows), "weeks": len({r["week"] for r in rows}), "codes": len({r["code"] for r in rows}),
           "metalRows": sum(r["code"] in METALS for r in rows),
           "first": min(r["week"] for r in rows).isoformat(), "last": max(r["week"] for r in rows).isoformat(),
           "methods": {m: summary([outcome(r, m) for r in rows]) for m in METHODS}, "gains": {}}
    for method in MODELS:
        out["gains"][method] = {f"{key}Vs{ref}": compare(rows, method, ref, key)
                                for ref in ("default", "nochange") for key in ("score", "error")}
    return out


def verdict(walk: dict, final: dict, method: str) -> bool:
    low, high = fc.COVERAGE_ALL
    recent_low, recent_high = fc.COVERAGE_RECENT
    stats = walk["methods"]
    return (walk["gains"][method]["scoreVsdefault"]["low"] > 0
            and final["gains"][method]["scoreVsdefault"]["gain"] > 0
            and low <= stats[method]["coverage"] <= high
            and recent_low <= final["methods"][method]["coverage"] <= recent_high
            and stats[method]["medianError"] <= min(stats["default"]["medianError"], stats["nochange"]["medianError"]))


def slices(rows: list[dict], key) -> dict:
    groups: dict = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    out = {}
    for name in sorted(groups):
        scores = {m: summary([outcome(r, m) for r in groups[name]])["score"] for m in METHODS}
        out[name] = {"rows": len(groups[name]), **{m: 1 - scores[m] / scores["default"] for m in MODELS}}
    return out


def study(points_by_code: dict, mapper=map) -> dict:
    closes = usable(points_by_code)
    scored, epochs = walk_forward(build_rows(closes, mapper), mapper)
    weeks = sorted({r["week"] for r in scored})
    edge = weeks[-FINAL_WEEKS]
    walk = measure([r for r in scored if r["week"] < edge])
    final = measure([r for r in scored if r["week"] >= edge])
    return {"codes": len(closes), "dropped": sorted(set(points_by_code) - set(closes)), "walk": walk, "final": final,
            "epochs": epochs, "passes": {m: verdict(walk, final, m) for m in MODELS},
            "years": slices(scored, lambda r: str(r["week"].year)), "byCode": slices(scored, lambda r: r["code"])}


def seal(body: dict, env, folder: Path) -> int:
    import accuracy_report
    folder.mkdir(parents=True, exist_ok=True)
    count = 0
    for name in ("STUDY_PUBKEY", "GHEYMAT_OWNER_PUBKEY"):
        key = (env.get(name) or "").strip()
        if accuracy_report.valid_public_key(key):
            count += 1
            (folder / f"study-{count}.bin").write_bytes(
                accuracy_report.encrypt_report(key, json.dumps(body, default=str).encode("utf-8")))
    return count


def run(env, source: Path, folder: Path, log, clock=time.monotonic) -> int:
    started = clock()
    try:
        with Pool(WORKERS) as pool:
            body = study(json.loads(source.read_text(encoding="utf-8")), pool.map)
        code = 0
    except Exception as e:
        body, code = {"failed": traceback.format_exc()}, 1
        log(f"study: failed ({type(e).__name__})")
    body["seconds"] = round(clock() - started)
    log(f"study: sealed={seal(body, env, folder)} seconds={body['seconds']}")
    return code


def main(argv=None, env=None, log=print) -> int:
    ap = argparse.ArgumentParser(description="Compare a pooled model with the published range on past weeks.")
    ap.add_argument("command", choices=("fetch", "run"))
    ap.add_argument("--history", required=True)
    ap.add_argument("--out", default=".study-out")
    args = ap.parse_args(argv)
    env = os.environ if env is None else env
    if args.command == "run":
        return run(env, Path(args.history), Path(args.out), log)
    try:
        return fetch(env, Path(args.history), log)
    except (Exception, SystemExit) as e:
        log(f"study: history failed ({type(e).__name__})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
