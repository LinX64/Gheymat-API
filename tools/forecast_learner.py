#!/usr/bin/env python3
from __future__ import annotations

import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import fmean

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cadence
import forecast_track
import gheymat_forecast as fc

KEY = forecast_track.LEARNER_KEY
WEIGHTS_KEY = "learnerWeights"
SINCE = date(2026, 12, 26)
PRIMARY_CODE = "usd"
EXPERTS = ("default", "challenger", "noChange", "shadow")
SCORED = ("learner", "default", "noChange")
PARTS = ("range", "middle")
MEMORY_WEEKS = 52
RATE = math.sqrt(8 * math.log(len(EXPERTS)) / MEMORY_WEEKS)
SHARE = 1 / MEMORY_WEEKS
START = {"range": {"default": 0.09, "challenger": 0.14, "noChange": 0.53, "shadow": 0.24},
         "middle": {"default": 0.29, "challenger": 0.16, "noChange": 0.31, "shadow": 0.24}}
RECORD_FROM_DAY = 3
PROMOTION_WEEKS = fc.MIN_BACKTEST_WEEKS
PROMOTION_NOTE = "The forecast learner met its promotion rule. Nothing was switched."


def average(weights: dict, values: dict) -> float:
    return sum(weights[n] * v for n, v in values.items()) / sum(weights[n] for n in values)


def combine(weights: dict, experts: dict) -> list[float]:
    low, high = (average(weights["range"], {n: band[i] for n, band in experts.items()}) for i in (0, 2))
    middle = average(weights["middle"], {n: band[1] for n, band in experts.items()})
    return [low, min(max(middle, low), high), high]


def loss(part: str, band: list[float], row: dict) -> float:
    if part == "range":
        return fc.interval_score(band[0], band[2], row["actual"]) / row["basis"]
    return abs(band[1] - row["actual"]) / row["basis"]


def row_losses(part: str, weights: dict, row: dict) -> dict:
    known = {n: loss(part, band, row) for n, band in row["experts"].items()}
    missing = average(weights[part], known)
    return {n: known.get(n, missing) for n in EXPERTS}


def update(weights: dict, rows: list[dict]) -> dict:
    if not rows:
        return weights
    out = {}
    for part in PARTS:
        found = [row_losses(part, weights, row) for row in rows]
        losses = {n: fmean(f[n] for f in found) for n in EXPERTS}
        top = max(losses.values()) or 1.0
        raw = {n: weights[part][n] * math.exp(-RATE * losses[n] / top) for n in EXPERTS}
        total = sum(raw.values())
        out[part] = {n: (1 - SHARE) * v / total + SHARE / len(EXPERTS) for n, v in raw.items()}
    return out


def closed(week: dict, day: str) -> bool:
    grace = timedelta(days=forecast_track.FINAL_AFTER_DAYS if week["waiting"] else 0)
    return date.fromisoformat(week["target"]) + grace <= date.fromisoformat(day)


def weights_by_week(weeks: dict, start: dict) -> dict:
    weights, waiting, out = start, [], {}
    for basis in sorted(weeks):
        for earlier in [w for w in waiting if closed(weeks[w], basis)]:
            weights = update(weights, weeks[earlier]["rows"])
            waiting.remove(earlier)
        out[basis] = weights
        waiting.append(basis)
    return out


def triple(values) -> list[float]:
    low, middle, high = map(float, values)
    return [low, middle, high]


def read_week(record: dict) -> dict:
    entries, defaults = record[KEY], record["codes"]
    rows = [{"code": code, "basis": float(e["basis"]), "actual": float(defaults[code]["actual"]),
             "regime": e["regime"], "learner": triple((e["low"], e["likely"], e["high"])),
             "experts": {n: triple(e["experts"][n]) for n in EXPERTS if n in e["experts"]}}
            for code, e in entries.items() if defaults[code].get("actual") is not None]
    return {"target": max(e["target"] for e in entries.values()), "rows": rows,
            "waiting": any(forecast_track._unresolved(defaults[code]) for code in entries)}


def read_weeks(records, log) -> dict:
    weeks, seen, damaged = {}, set(), 0
    for record in sorted(records, key=lambda r: r["date"]):
        week = forecast_track._week_of(record["date"])
        if record.get(KEY) and record["date"] >= SINCE.isoformat() and week not in seen:
            try:
                weeks[record["date"]] = read_week(record)
                seen.add(week)
            except (KeyError, TypeError, ValueError, AttributeError):
                damaged += 1
    if damaged:
        log(f"learner: {damaged} damaged weeks left out")
    return weeks


def no_change_band(series, day: date) -> list[float] | None:
    first = day - timedelta(days=fc.LOOKBACK_DAYS)
    sizes = sorted(abs(r) for b, t, r, _ in series.returns_for() if first <= b and t <= day)
    if len(sizes) < fc.MIN_RETURNS_FOR_BAND:
        return None
    width = fc.quantile(sizes, fc.BAND)
    return [-width, 0.0, width]


def experts_for(series, day: date, default: dict, shadow) -> dict:
    out = {"default": triple((default["low"], default["likely"], default["high"]))}
    for name, band in (("challenger", fc.method_band(series, day, fc.CHALLENGER)),
                       ("noChange", no_change_band(series, day))):
        if band is not None:
            out[name] = [default["basis"] * math.exp(v) for v in band]
    if shadow:
        out["shadow"] = triple((shadow["low"], shadow["likely"], shadow["high"]))
    return out


def entry_for(series, record: dict, code: str, weights: dict, recorded_at: str) -> dict | None:
    import forecast_eval
    default, day = record["codes"][code], date.fromisoformat(record["date"])
    experts = experts_for(series, day, default, (record.get(forecast_track.WEEKLY_KEY) or {}).get(code))
    if "noChange" not in experts:
        return None
    low, middle, high = combine(weights, experts)
    return {"target": default["target"], "basis": default["basis"], "low": fc.price_digits(low),
            "likely": fc.price_digits(middle), "high": fc.price_digits(high),
            "experts": {n: [fc.price_digits(v) for v in band] for n, band in experts.items()},
            "regime": forecast_eval.sigma_percentile(series, day), "recordedAt": recorded_at}


def week_days(records: dict, today: date) -> list[str]:
    week = forecast_track._week_of(today.isoformat())
    if (today - week).days < RECORD_FROM_DAY:
        return []
    return [d for d in sorted(records) if d >= SINCE.isoformat() and forecast_track._week_of(d) == week]


def choose_basis(records: dict, days: list[str], currencies: set) -> str | None:
    found = [d for d in days if currencies & set(records[d].get("codes") or {})]
    return max(found, key=lambda d: (PRIMARY_CODE in records[d]["codes"],
                                     bool(records[d].get(forecast_track.WEEKLY_KEY))), default=None)


def note_unused_weekly(records: dict, days: list[str], log) -> None:
    entries = [e for d in days for e in (records[d].get(KEY) or {}).values()]
    if (any(records[d].get(forecast_track.WEEKLY_KEY) for d in days)
            and entries and not any("shadow" in e["experts"] for e in entries)):
        log("learner: the weekly forecast was not used this week")


def record_week(state: dict, basis: str, daily: dict, now: datetime, log) -> None:
    import gheymat_ai
    record, today = state["records"][basis], gheymat_ai.tehran_today(now).isoformat()
    weeks = read_weeks(state["records"].values(), log)
    if not weeks:
        log("learner: no earlier weeks, starting weights used")
    weights = weights_by_week({**weeks, basis: {"target": basis, "rows": [], "waiting": False}}, START)[basis]
    entries = {}
    for code in sorted(set(daily["codes"]) & set(record["codes"])):
        default = record["codes"][code]
        points = [p for p in gheymat_ai.points_from_series(daily["codes"][code]) if p["date"] <= basis]
        if today < default["target"] and points and points[-1] == {"date": basis, "price": default["basis"]}:
            entry = entry_for(fc.Series(fc.clean_series(points)), record, code, weights, gheymat_ai.iso(now))
            if entry:
                entries[code] = entry
    if entries:
        record[KEY] = entries
        record[WEIGHTS_KEY] = {part: {n: round(v, 6) for n, v in weights[part].items()} for part in PARTS}
        state["changed"] = True
        saved = forecast_track.flush(state, log)
        log(f"learner: recorded {len(entries) if saved else 0} codes")


def step(env, now: datetime, load_daily, log) -> None:
    import gheymat_ai
    import weekly_shadow
    state = forecast_track.open_state(env.get("GHEYMAT_STATE_DIR"), log, env)
    if state is None:
        return
    records = state["records"]
    days = week_days(records, gheymat_ai.tehran_today(now))
    if days and not any(KEY in records[d] for d in days):
        daily = (load_daily or weekly_shadow.published_daily)()
        if daily is None:
            log("::warning::learner: no history")
            return
        basis = choose_basis(records, days, set(daily["codes"]))
        if basis is not None:
            record_week(state, basis, daily, now, log)
    note_unused_weekly(records, days, log)


def score(name: str, row: dict) -> dict:
    band = row["learner"] if name == "learner" else row["experts"][name]
    return {**{part: loss(part, band, row) for part in PARTS}, "inside": band[0] <= row["actual"] <= band[2]}


def means(scores: list[dict]) -> dict:
    return {key: fmean(s[key] for s in scores) for key in (*PARTS, "inside")}


def switch_rows(weeks: dict, name: str) -> dict:
    out: dict = {}
    for basis, week in sorted(weeks.items()):
        for row in week["rows"]:
            found = score(name, row)
            out.setdefault(row["code"], []).append({
                "basisDate": date.fromisoformat(basis), "inside": found["inside"],
                "intervalScore": found["range"], "pct": row["regime"]})
    return {code: rows for code, rows in out.items() if len(rows) >= PROMOTION_WEEKS}


def promotion(weeks: dict, totals: dict) -> dict:
    import forecast_eval
    if len(weeks) < PROMOTION_WEEKS:
        return {"met": False, "reason": "weeks"}
    decision = forecast_eval.switch_decision(switch_rows(weeks, "default"), switch_rows(weeks, "learner"))
    if not decision["switch"]:
        return {"met": False, "reason": decision["reason"]}
    if totals["learner"]["middle"] > min(totals["default"]["middle"], totals["noChange"]["middle"]):
        return {"met": False, "reason": "middle-error"}
    return {"met": True, "reason": decision["reason"], "note": PROMOTION_NOTE}


def summary(records: list[dict], log) -> dict:
    newest = max((r["date"] for r in records), default=SINCE.isoformat())
    recorded = read_weeks(records, log)
    weeks = {basis: week for basis, week in recorded.items() if week["rows"] and closed(week, newest)}
    weekly = {basis: {name: means([score(name, row) for row in week["rows"]]) for name in SCORED}
              for basis, week in weeks.items()}
    totals = {name: means([w[name] for w in weekly.values()]) for name in SCORED} if weekly else None
    return {"since": SINCE.isoformat(), "independentWeeks": len(weeks), "totals": totals,
            "weights": {r["date"]: r[WEIGHTS_KEY] for r in records if r["date"] in recorded and WEIGHTS_KEY in r},
            "weeks": {basis: {"codes": len(weeks[basis]["rows"]), **weekly[basis]} for basis in weeks},
            "promotion": promotion(weeks, totals)}


def report(feed_dir, env, log) -> dict | None:
    import headline_log
    try:
        path = Path(feed_dir) / forecast_track.FILE_NAME
        keys = headline_log.state_keys(env, forecast_track.INFO)
        if not keys or not path.is_file():
            return None
        out = summary(forecast_track._decrypt(keys, path.read_bytes()), log)
        log(f"report: learner weeks={out['independentWeeks']} rule={'met' if out['promotion']['met'] else 'open'}")
        return out
    except Exception as e:
        log(f"report: learner failed ({type(e).__name__})")
        return None


def main(env=None, now=None, load_daily=None, log=print) -> int:
    now = now or datetime.now(timezone.utc)
    try:
        if not cadence.in_day_window(now.timestamp()):
            step(os.environ if env is None else env, now, load_daily, log)
    except (Exception, SystemExit) as e:
        log(f"learner: failed ({type(e).__name__})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
