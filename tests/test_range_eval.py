import math
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import gheymat_forecast as fc
import range_eval as re_

END = date(2026, 11, 30)


def closes(seed=1, days=1800, end=END, tail=4, sigma=0.01):
    rng = random.Random(seed)
    price = 100000.0
    out = []
    for i in range(days):
        z = rng.gauss(0, 1) / math.sqrt(rng.gammavariate(tail / 2, 2 / tail)) * math.sqrt((tail - 2) / tail)
        price *= math.exp(sigma * z)
        out.append((end - timedelta(days=days - 1 - i), price))
    return out


def daily(points):
    return {d.isoformat(): [p, p] for d, p in points}


def row(day, r, lo=-1.0, hi=1.0, flat=False):
    return {"date": day, "target": day + timedelta(days=7), "r": r, "sigma": 1.0, "flat": flat,
            "bands": dict.fromkeys(re_.VARIANTS, (lo, hi))}


def test_r0_matches_the_published_band():
    series = fc.Series(closes())
    returns = series.returns_for(None)
    rng = random.Random(3)
    for _ in range(20):
        day = series.dates[rng.randrange(900, len(series.dates))]
        sigma = series.sigma_at(day)
        low, _, high = fc.band_at(returns, day, sigma)
        lo, hi = re_.shapes(re_.standardized(returns, day))["r0"]
        assert (lo * sigma, hi * sigma) == pytest.approx((low, high))


def test_standardized_needs_enough_returns():
    series = fc.Series(closes(days=200))
    assert re_.standardized(series.returns_for(None), series.dates[-1]) is None


def test_bands_do_not_use_later_data():
    base = closes(days=1500)
    cut = len(base) - 40
    day = base[cut][0]
    other = base[:cut + 1] + [(d, p * 3) for d, p in base[cut + 1:]]
    start = day - timedelta(days=100)
    one = {r["date"]: r for r in re_.replay(fc.Series(base), start, END)}
    two = {r["date"]: r for r in re_.replay(fc.Series(other), start, END)}
    assert one[day]["r"] != two[day]["r"]
    assert one[day]["bands"] == two[day]["bands"]
    assert set(one[day]["bands"]) == set(re_.VARIANTS)


def test_shapes_centre_and_symmetry():
    z = sorted(random.Random(5).gauss(0.4, 1) for _ in range(500))
    s = re_.shapes(z)
    q10, q50, q90 = (fc.quantile(z, q) for q in (0.1, 0.5, 0.9))
    assert s["r0"] == (q10, q90)
    assert s["r1"] == pytest.approx((q10 - q50, q90 - q50))
    assert s["r1"][1] - s["r1"][0] == pytest.approx(q90 - q10)
    assert s["r2"][0] == -s["r2"][1]
    assert s["r2"][1] - s["r2"][0] >= q90 - q10


def test_margin():
    assert re_.margin([1.0] * (re_.MIN_SCORES - 1)) == 0.0
    scores = [float(i) for i in range(1, 101)]
    assert re_.margin(list(reversed(scores))) == 81.0
    assert re_.margin([float(i) for i in range(1, 51)]) == 41.0
    assert re_.margin([-2.0] * 60) == -2.0


def test_r3_falls_back_when_the_band_inverts(monkeypatch):
    series = fc.Series(closes(days=1500))
    monkeypatch.setattr(re_, "margin", lambda scores: -1000.0)
    rows = re_.replay(series, END - timedelta(days=60), END)
    assert rows and all(r["bands"]["r3"] == r["bands"]["r0"] for r in rows)


def test_r3_widens_by_the_margin(monkeypatch):
    series = fc.Series(closes(days=1500))
    monkeypatch.setattr(re_, "margin", lambda scores: 0.5)
    for r in re_.replay(series, END - timedelta(days=30), END):
        lo, hi = r["bands"]["r0"]
        assert r["bands"]["r3"] == pytest.approx((lo - 0.5 * r["sigma"], hi + 0.5 * r["sigma"]))


def test_flat_marks_repeated_closes():
    points = closes(days=1500)
    held = points[-20][1]
    points = points[:-20] + [(d, held) for d, _ in points[-20:-14]] + points[-14:]
    rows = {r["date"]: r["flat"] for r in re_.replay(fc.Series(points), END - timedelta(days=40), END)}
    assert rows[points[-20][0]] is False
    assert rows[points[-18][0]] is True and rows[points[-15][0]] is True
    assert rows[points[-13][0]] is False


def test_tally_counts():
    d1, d2, d3, old = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3), date(2026, 5, 1)
    rows = {"a": [row(old, 5.0), row(d1, 0.0), row(d2, 2.0), row(d3, 0.5)],
            "b": [row(d1, 0.5), row(d2, -3.0), row(d3, 1.5)],
            "c": [row(d1, 0.1), row(d2, 0.2)]}
    out = re_.tally(rows, d1)
    for variant in re_.VARIANTS:
        t = out[variant]
        assert (t["n"], t["inside"], t["above"], t["below"]) == (8, 5, 2, 1)
        assert (t["days"], t["shockDays"], t["nExShock"], t["insideExShock"]) == (3, 1, 5, 4)
        assert t["width"] == pytest.approx(math.exp(1) - math.exp(-1))
    width = math.exp(1) - math.exp(-1)
    misses = (math.exp(2) - math.exp(1)) + (math.exp(-1) - math.exp(-3)) + (math.exp(1.5) - math.exp(1))
    assert out["r0"]["score"] == pytest.approx(width + 10 * misses / 8)


def test_shock_days_are_per_variant_but_calm_days_come_from_r0():
    d1, d2 = date(2026, 6, 1), date(2026, 6, 2)

    def wide(day, r):
        out = row(day, r)
        out["bands"] = {**out["bands"], "r2": (-5.0, 5.0)}
        return out

    out = re_.tally({"a": [wide(d1, 0.0), wide(d2, 2.0)], "b": [wide(d1, 0.5), wide(d2, -3.0)]}, d1)
    assert (out["r0"]["shockDays"], out["r2"]["shockDays"]) == (1, 0)
    assert (out["r0"]["nExShock"], out["r0"]["insideExShock"]) == (2, 2)
    assert (out["r2"]["nExShock"], out["r2"]["insideExShock"]) == (2, 2)
    assert out["r2"]["inside"] == 4


def test_tally_empty():
    t = re_.tally({"a": [row(date(2026, 1, 1), 0.0)]}, date(2026, 6, 1))["r0"]
    assert t["n"] == 0 and t["score"] is None and t["width"] is None and t["days"] == 0


def test_heavy_tailed_series_is_covered_near_the_band():
    series = fc.Series(closes(seed=11, days=5200))
    start = END - timedelta(days=4000)
    out = re_.tally({"a": re_.replay(series, start, END)}, start)
    for variant in ("r0", "r3"):
        assert abs(out[variant]["inside"] / out[variant]["n"] - fc.BAND) <= 0.05
    assert out["r0"]["n"] > 3000


def test_evaluate_shape_and_lines():
    codes = {"alpha": daily(closes(seed=1, days=1500)), "beta": daily(closes(seed=2, days=1500)), "empty": {}}
    result = re_.evaluate(codes, END, lambda: 0.0, 1.0)
    assert result["partial"] is False and set(result["codes"]) == {"alpha", "beta"}
    assert set(result["recent"]) == set(re_.VARIANTS)
    assert result["recent"]["r0"]["n"] == sum(c["n"] for c in result["codes"].values()) > 200
    assert result["since"]["r0"]["n"] == 0
    assert result["afterFlat"] == {"n": 0, "inside": 0}
    lines = re_.lines(result)
    assert len(lines) == len(re_.VARIANTS) + 1
    assert lines[0].startswith("report: range r0 n=") and " shock_days=" in lines[0]
    assert lines[-1] == "report: range after-flat n=0 inside=0"
    assert not any("alpha" in line or "beta" in line or "2026" in line for line in lines)


def test_since_lines_only_when_scored(monkeypatch):
    monkeypatch.setattr(re_, "RANGE_SINCE", END - timedelta(days=30))
    result = re_.evaluate({"alpha": daily(closes(days=1500))}, END, lambda: 0.0, 1.0)
    assert 0 < result["since"]["r0"]["n"] < result["recent"]["r0"]["n"]
    lines = re_.lines(result)
    assert sum(line.startswith("report: range-since r") for line in lines) == len(re_.VARIANTS)
    since = next(line for line in lines if line.startswith("report: range-since"))
    assert f" days={result['since']['r0']['days']} shock_days={result['since']['r0']['shockDays']}" in since
    assert 0 < result["since"]["r0"]["days"] < result["recent"]["r0"]["days"]


def test_one_bad_series_is_skipped_not_fatal():
    codes = {"alpha": daily(closes(days=1500)), "bad": {"not-a-date": [1, 1]}, "worse": {"2026-01-01": 5}}
    result = re_.evaluate(codes, END, lambda: 0.0, 1.0)
    assert set(result["codes"]) == {"alpha"} and result["skipped"] >= 1
    assert f"report: range skipped={result['skipped']}" in re_.lines(result)


def test_clock_past_deadline_gives_partial():
    result = re_.evaluate({"alpha": daily(closes(days=1500))}, END, lambda: 5.0, 5.0)
    assert result["partial"] is True and result["codes"] == {}
    assert re_.lines(result)[-1] == "report: range partial"


def test_full_set_runs_fast():
    codes = {f"c{i:02d}": daily(closes(seed=i, days=5200)) for i in range(33)}
    started = time.perf_counter()
    result = re_.evaluate(codes, END, time.perf_counter, time.perf_counter() + 60)
    assert time.perf_counter() - started < 10
    assert result["partial"] is False and len(result["codes"]) == 33


def since_counts(monkeypatch, points):
    monkeypatch.setattr(re_, "RANGE_SINCE", END - timedelta(days=10))
    return re_.evaluate({"alpha": daily(points)}, END, lambda: 0.0, 1.0)


def test_only_finished_forecasts_are_tallied(monkeypatch):
    points = closes(days=1500)
    result = since_counts(monkeypatch, points)
    assert result["since"]["r0"]["n"] == 4
    unfinished = [r for r in re_.replay(fc.Series(points), END - timedelta(days=10), END)
                  if r["date"] > END - timedelta(days=fc.HORIZON_DAYS)]
    assert unfinished


def test_a_missing_target_close_does_not_drop_a_finished_forecast(monkeypatch):
    points = [(d, p) for d, p in closes(days=1500) if d != END - timedelta(days=2)]
    assert since_counts(monkeypatch, points)["since"]["r0"]["n"] == 4


def test_after_flat_excludes_unfinished_forecasts(monkeypatch):
    points = closes(days=1500)
    points[-7:] = [(d, points[-7][1]) for d, _ in points[-7:]]
    rows = re_.replay(fc.Series(points), END - timedelta(days=10), END)
    assert any(r["flat"] and r["date"] > END - timedelta(days=fc.HORIZON_DAYS) for r in rows)
    assert since_counts(monkeypatch, points)["afterFlat"]["n"] == 0
