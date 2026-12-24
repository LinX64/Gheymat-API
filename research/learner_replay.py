from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import time
import traceback
from datetime import date, timedelta
from multiprocessing import Pool
from pathlib import Path
from statistics import fmean, median

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import accuracy_report
import forecast_learner as fl
import gheymat_ai
import gheymat_forecast as fc

WEEK = timedelta(days=fc.HORIZON_DAYS)
SLACK = timedelta(days=fc.TARGET_SLACK_DAYS)
FINAL_WEEKS = 52
BLOCK_WEEKS = 4
DRAWS = 2000
SEED = 20261224
METHODS = ("learner", "equal", "default", "challenger", "noChange")
END = "9999-01-01"


def saturdays(first: date, last: date) -> list[date]:
    day = first + timedelta(days=(5 - first.weekday()) % 7)
    return [day + i * WEEK for i in range((last - day).days // 7 + 1)]


def code_rows(job) -> list[dict]:
    code, points = job
    closes = fc.clean_series(points)
    if not closes:
        return []
    series, past, out = fc.Series(closes), [], []
    for anchor in saturdays(series.dates[0], series.dates[-1] - WEEK):
        basis = series.close_on_or_before(anchor, anchor - SLACK)
        band = fc.method_band(series, basis[0], fc.DEFAULT_METHOD) if basis else None
        found = series.close_on_or_before(basis[0] + WEEK, basis[0] + WEEK - SLACK) if band else None
        if found is None or found[0] <= basis[0]:
            continue
        (day, price), actual = basis, found[1]
        low, middle, high = (price * fc.math.exp(v) for v in band)
        settled = [p for p in past if p[0] <= day]
        past.append((day + WEEK, abs(middle - actual) / actual, abs(price - actual) / actual))
        if len(settled) < fc.MIN_BACKTEST_WEEKS:
            continue
        likely = fc.apply_skill(middle, price, median(p[1] for p in settled), median(p[2] for p in settled))
        experts = fl.experts_for(series, day, {"basis": price, "low": low, "likely": likely, "high": high}, None)
        if {"challenger", "noChange"} <= set(experts):
            out.append({"code": code, "anchor": anchor.isoformat(), "day": day.isoformat(), "basis": price,
                        "actual": actual, "experts": experts})
    return out


def weeks_of(rows: list[dict]) -> dict:
    groups: dict = {}
    for row in rows:
        groups.setdefault(row["anchor"], []).append(row)
    return {min(r["day"] for r in group): {
        "target": (max(date.fromisoformat(r["day"]) for r in group) + WEEK).isoformat(), "rows": group,
        "waiting": False} for group in groups.values()}


def score(name: str, row: dict, weights: dict) -> dict:
    mixes = {"learner": weights, "equal": fl.EQUAL}
    band = fl.combine(mixes[name], row["experts"]) if name in mixes else row["experts"][name]
    return {**{part: fl.loss(part, band, row) for part in fl.PARTS}, "inside": band[0] <= row["actual"] <= band[2]}


def gain(pairs: list[tuple[float, float]]) -> dict:
    rng, size, draws = random.Random(SEED), min(BLOCK_WEEKS, len(pairs)), []
    for _ in range(DRAWS):
        picked = []
        while len(picked) < len(pairs):
            first = rng.randrange(len(pairs) - size + 1)
            picked += pairs[first:first + size]
        draws.append(1 - sum(p[1] for p in picked) / sum(p[0] for p in picked))
    draws.sort()
    return {"gain": 1 - sum(p[1] for p in pairs) / sum(p[0] for p in pairs),
            "low": fc.quantile(draws, 0.025), "high": fc.quantile(draws, 0.975)}


def measure(weekly: list[dict]) -> dict:
    return {"weeks": len(weekly), "means": {n: fl.means([w[n] for w in weekly]) for n in METHODS},
            "gains": {f"{part}Vs{ref}": gain([(w[ref][part], w["learner"][part]) for w in weekly])
                      for part in fl.PARTS for ref in ("default", "noChange")}}


def starting_weights(everything: dict, final: dict) -> dict:
    means = everything["means"]
    better = {part: means["learner"][part] < means["default"][part] for part in fl.PARTS}
    return {part: {n: round(v, 2) for n, v in final[part].items()} if better[part] else fl.EQUAL[part]
            for part in fl.PARTS}


def study(rows: list[dict]) -> dict:
    weeks = weeks_of(rows)
    path = fl.weights_by_week({**weeks, END: {"target": END, "rows": [], "waiting": False}}, fl.EQUAL)
    days = sorted(weeks)
    weekly = [{n: fl.means([score(n, row, path[d]) for row in weeks[d]["rows"]]) for n in METHODS} for d in days]
    everything = measure(weekly)
    return {"first": days[0], "last": days[-1], "rows": len(rows), "codes": len({r["code"] for r in rows}),
            "rowsPerWeek": fmean(len(w["rows"]) for w in weeks.values()), "all": everything,
            "earlier": measure(weekly[:-FINAL_WEEKS]), "final": measure(weekly[-FINAL_WEEKS:]),
            "path": {d: path[d] for d in days[::26]}, "end": path[END],
            "start": starting_weights(everything, path[END])}


def main(env=None, log=print) -> int:
    env, started = os.environ if env is None else env, time.monotonic()
    try:
        with tempfile.TemporaryDirectory() as work:
            daily = accuracy_report.fetch_daily(env, work)
        jobs = [(code, gheymat_ai.points_from_series(series)) for code, series in sorted(daily["codes"].items())]
        with Pool(4) as pool:
            rows = [row for found in pool.map(code_rows, jobs, chunksize=1) for row in found]
        body, code = study(rows), 0
    except (Exception, SystemExit) as e:
        body, code = {"failed": traceback.format_exc()}, 1
        log(f"replay: failed ({type(e).__name__})")
    folder = Path(".replay-out")
    folder.mkdir(exist_ok=True)
    (folder / "replay.bin").write_bytes(accuracy_report.encrypt_report(env["REPLAY_PUBKEY"], json.dumps(body).encode()))
    log(f"replay: sealed seconds={round(time.monotonic() - started)}")
    return code


if __name__ == "__main__":
    sys.exit(main())
