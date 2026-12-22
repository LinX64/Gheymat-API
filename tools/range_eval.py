from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from datetime import date, timedelta

import gheymat_forecast as fc

EVAL_DAYS = 140
CALIBRATION_DAYS = 365
MIN_SCORES = 50
SHOCK_SHARE = 0.5
FLAT_DAYS = 3
RANGE_SECONDS = 20
RANGE_SINCE = date(2026, 12, 17)
VARIANTS = ("r0", "r1", "r2", "r3")


def standardized(returns, basis_date):
    first = bisect_left(returns, basis_date - timedelta(days=fc.LOOKBACK_DAYS), key=lambda row: row[0])
    last = bisect_right(returns, basis_date, key=lambda row: row[1])
    if last - first < fc.MIN_RETURNS_FOR_BAND:
        return None
    return sorted(r / s for _, _, r, s in returns[first:last])


def shapes(z):
    q10, q50, q90 = (fc.quantile(z, q) for q in (fc.Q_LOW, fc.Q_MID, fc.Q_HIGH))
    half = max(q90 - q50, q50 - q10)
    return {"r0": (q10, q90), "r1": (q10 - q50, q90 - q50), "r2": (-half, half)}


def margin(scores):
    n = len(scores)
    if n < MIN_SCORES:
        return 0.0
    rank = min(math.ceil(round((n + 1) * fc.BAND, 9)), n)
    return sorted(scores)[rank - 1]


def replay(series, start, end):
    returns = series.returns_for(None)
    first = start - timedelta(days=CALIBRATION_DAYS)
    rows = []
    scores = []
    oldest = settled = 0
    for b, t, r, s in returns:
        if not first <= b <= end:
            continue
        z = standardized(returns, b)
        if z is None:
            continue
        shape = shapes(z)
        while settled < len(rows) and rows[settled]["target"] <= b:
            settled += 1
        while oldest < settled and rows[oldest]["date"] < b - timedelta(days=CALIBRATION_DAYS):
            oldest += 1
        m = margin(scores[oldest:settled])
        lo, hi = shape["r0"]
        shape["r3"] = (lo - m, hi + m) if lo - m < hi + m else (lo, hi)
        i = bisect_left(series.dates, b)
        rows.append({"date": b, "target": t, "r": r, "sigma": s,
                     "bands": {v: (shape[v][0] * s, shape[v][1] * s) for v in VARIANTS},
                     "flat": i >= FLAT_DAYS - 1 and len(set(series.prices[i - FLAT_DAYS + 1:i + 1])) == 1})
        scores.append(max(lo * s - r, r - hi * s) / s)
    return rows


def tally(rows_by_code, start):
    out = {}
    calm = None
    for variant in VARIANTS:
        n = inside = above = below = 0
        score = width = 0.0
        by_day: dict = {}
        for rows in rows_by_code.values():
            for row in rows:
                if row["date"] < start:
                    continue
                lo, hi = row["bands"][variant]
                hit = lo <= row["r"] <= hi
                n += 1
                inside += hit
                above += row["r"] > hi
                below += row["r"] < lo
                score += fc.interval_score(math.exp(lo), math.exp(hi), math.exp(row["r"]))
                width += math.exp(hi) - math.exp(lo)
                day = by_day.setdefault(row["date"], [0, 0])
                day[0] += 1
                day[1] += hit
        shock = {day for day, (scored, hits) in by_day.items() if hits / scored < SHOCK_SHARE}
        if calm is None:
            calm = by_day.keys() - shock
        out[variant] = {"n": n, "inside": inside, "above": above, "below": below,
                        "score": score / n if n else None, "width": width / n if n else None,
                        "days": len(by_day), "shockDays": len(shock),
                        "insideExShock": sum(by_day[day][1] for day in calm),
                        "nExShock": sum(by_day[day][0] for day in calm)}
    return out


def evaluate(daily_codes, today, clock, deadline):
    import forecast_report
    start = today - timedelta(days=EVAL_DAYS)
    rows_by_code = {}
    partial = False
    skipped = 0
    for code in sorted(daily_codes):
        if clock() >= deadline:
            partial = True
            break
        series = daily_codes[code]
        try:
            closes = fc.clean_series(forecast_report.points_from_daily(series)) if isinstance(series, dict) else []
            if closes:
                rows_by_code[code] = [row for row in replay(fc.Series(closes), start, today)
                                      if row["date"] + timedelta(days=fc.HORIZON_DAYS) <= closes[-1][0]]
        except Exception:
            skipped += 1
    flat = [row for rows in rows_by_code.values() for row in rows if row["flat"] and row["date"] >= start]
    return {"recent": tally(rows_by_code, start), "since": tally(rows_by_code, RANGE_SINCE),
            "afterFlat": {"n": len(flat),
                          "inside": sum(1 for row in flat if row["bands"]["r0"][0] <= row["r"] <= row["bands"]["r0"][1])},
            "codes": {code: tally({code: rows}, start)["r0"] for code, rows in rows_by_code.items()},
            "partial": partial, "skipped": skipped}


def _counts(t):
    mean = "score=n/a width=n/a" if not t["n"] else f"score={t['score']:.4f} width={t['width']:.4f}"
    return (f"n={t['n']} inside={t['inside']} above={t['above']} below={t['below']} {mean} "
            f"days={t['days']} shock_days={t['shockDays']}")


def lines(result):
    out = [f"report: range {v} {_counts(result['recent'][v])}" for v in VARIANTS]
    out += [f"report: range-since {v} {_counts(result['since'][v])}" for v in VARIANTS if result["since"][v]["n"]]
    out.append(f"report: range after-flat n={result['afterFlat']['n']} inside={result['afterFlat']['inside']}")
    if result["skipped"]:
        out.append(f"report: range skipped={result['skipped']}")
    if result["partial"]:
        out.append("report: range partial")
    return out
