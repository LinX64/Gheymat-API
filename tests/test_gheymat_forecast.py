import importlib.util
import math
import pathlib
import random
from datetime import date, timedelta

import pytest

SPEC = importlib.util.spec_from_file_location(
    "gheymat_forecast", pathlib.Path(__file__).resolve().parents[1] / "tools" / "gheymat_forecast.py")
fc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fc)

END = date(2026, 11, 8)
TODAY = date(2026, 11, 9)
NOW = "2026-11-09T06:00:00Z"


def walk(seed=7, years=12, sigma=0.008, end=END, vol=None):
    rng = random.Random(seed)
    start = end - timedelta(days=years * 365)
    price = 50000.0
    points = []
    d = start
    while d <= end:
        if d.weekday() != fc.FRIDAY:
            s = vol(d) if vol else sigma
            price *= math.exp(rng.gauss(0.0, s))
            points.append({"date": d.isoformat(), "price": round(price, 2)})
        d += timedelta(days=1)
    return points


def test_random_walk_is_calibrated_and_sane():
    doc, reason = fc.build_forecast("usd", walk(), TODAY, NOW)
    assert reason is None
    assert abs(doc["coverage"] - fc.BAND) <= 0.03
    assert 0 < doc["low"] <= doc["likely"] <= doc["high"]
    assert doc["backtestWeeks"] >= fc.MIN_BACKTEST_WEEKS
    assert doc["target"] == (date.fromisoformat(doc["basis"]["date"]) + timedelta(days=7)).isoformat()
    assert doc["band"] == 0.8 and doc["horizonDays"] == 7 and doc["method"] == "filtered-quantile-v1"
    assert doc["track"] == [] and doc["signals"] == [] and doc["unusual"] is False
    assert doc["generatedAt"] == NOW


def test_band_ignores_future_data():
    points = walk()
    basis = date(2022, 6, 1)
    while basis.weekday() == fc.FRIDAY:
        basis += timedelta(days=1)
    before = fc.Series(fc.clean_series(points))
    band_before = fc.band_at(before.horizon_returns(), basis, before.sigma_at(basis))
    cut = basis.isoformat()
    perturbed = [p if p["date"] <= cut else {"date": p["date"], "price": p["price"] * 3.7} for p in points]
    after = fc.Series(fc.clean_series(perturbed))
    band_after = fc.band_at(after.horizon_returns(), basis, after.sigma_at(basis))
    assert band_before is not None
    assert band_before == band_after


def test_backtest_weeks_ignore_future_data():
    points = walk()
    cut = date(2022, 6, 1)
    weeks = fc.backtest(fc.Series(fc.clean_series(points)), fc.Series(fc.clean_series(points)).horizon_returns())
    perturbed = [p if p["date"] <= cut.isoformat() else {"date": p["date"], "price": p["price"] * 0.4}
                 for p in points]
    s2 = fc.Series(fc.clean_series(perturbed))
    weeks2 = fc.backtest(s2, s2.horizon_returns())
    early = [w for w in weeks if w["basisDate"] + timedelta(days=7) <= cut]
    early2 = [w for w in weeks2 if w["basisDate"] + timedelta(days=7) <= cut]
    assert early and early == early2


def test_short_history_publishes_nothing():
    doc, reason = fc.build_forecast("gram", walk(years=2), TODAY, NOW)
    assert doc is None and reason == "history"


def test_stale_basis_publishes_nothing():
    doc, reason = fc.build_forecast("usd", walk(), TODAY + timedelta(days=5), NOW)
    assert doc is None and reason in ("basis-stale", "recent-gap")


def test_recent_gap_publishes_nothing():
    points = [p for p in walk() if not ("2026-10-01" <= p["date"] <= "2026-10-12")]
    doc, reason = fc.build_forecast("usd", points, TODAY, NOW)
    assert doc is None and reason == "recent-gap"


def test_basis_must_match_published_history_close():
    points = walk()
    last = points[-1]
    ok, reason = fc.build_forecast("usd", points, TODAY, NOW, history_close=last)
    assert reason is None and ok["basis"] == {"date": last["date"], "price": last["price"]}
    doc, reason = fc.build_forecast("usd", points, TODAY, NOW,
                                    history_close={"date": last["date"], "price": last["price"] + 100})
    assert doc is None and reason == "basis-mismatch"


def test_volatility_shift_fails_plain_quantiles_but_not_filtered():
    shift = END - timedelta(days=420)
    points = walk(vol=lambda d: 0.03 if d >= shift else 0.004)
    doc, reason = fc.build_forecast("usd", points, TODAY, NOW, method="eq")
    assert doc is None and reason in ("calibration", "calibration-recent")
    series = fc.Series(fc.clean_series(points))
    weeks = fc.backtest(series, series.horizon_returns(), "fhs")
    recent = fc.coverage(weeks[-fc.RECENT_WEEKS:])
    assert abs(recent - fc.BAND) <= 0.10


def test_plain_quantile_method_still_available():
    doc, reason = fc.build_forecast("usd", walk(), TODAY, NOW, method="eq")
    assert reason is None and doc["method"] == "empirical-quantile-v1"


def test_ewma_sigma_uses_only_past_prices():
    prices = [100.0 * math.exp(0.01 * (i % 5 - 2)) for i in range(200)]
    base = fc.ewma_sigma(prices)
    changed = fc.ewma_sigma(prices[:120] + [p * 2 for p in prices[120:]])
    assert base[:120] == changed[:120]
    assert all(s >= fc.MIN_SIGMA for s in base)


def test_unusual_week_is_flagged_without_changing_numbers():
    points = walk()
    for p in points[-3:]:
        p["price"] = round(p["price"] * 1.07, 2)
    doc, reason = fc.build_forecast("usd", points, TODAY, NOW)
    assert reason is None and doc["unusual"] is True
    assert doc["basis"]["price"] == points[-1]["price"]


def test_shock_beyond_history_is_withheld_by_sanity_gate():
    points = walk()
    for p in points[-3:]:
        p["price"] = round(p["price"] * 1.25, 2)
    doc, reason = fc.build_forecast("usd", points, TODAY, NOW)
    assert doc is None and reason == "sanity"


def skill_weeks(count, err, naive_err):
    return [{"err": err, "naiveErr": naive_err}] * count


@pytest.mark.parametrize(("weeks", "skilled"), [
    ([], False),
    (skill_weeks(60, 0.019, 0.021), True),
    (skill_weeks(60, 0.021, 0.021), False),
    (skill_weeks(60, 0.025, 0.021), False),
    (skill_weeks(200, 0.010, 0.020) + skill_weeks(52, 0.022, 0.019), False),
    (skill_weeks(200, 0.025, 0.020) + skill_weeks(52, 0.010, 0.019), False),
    (skill_weeks(30, 0.022, 0.019) + skill_weeks(52, 0.010, 0.019), True),
])
def test_middle_needs_skill_overall_and_recently(weeks, skilled):
    assert fc.beats_no_change(weeks) is skilled


@pytest.mark.parametrize(("mape", "skilled", "expected"), [
    (1.9, True, (101.0, 1.9)),
    (1.9, False, (100.0, 2.1)),
    (2.5, False, (100.0, 2.5)),
])
def test_middle_and_its_error_follow_the_skill_check(mape, skilled, expected):
    assert fc.apply_skill(101.0, 100.0, mape, 2.1, skilled) == expected


def test_quantile_interpolates():
    assert fc.quantile([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(2.5)
    assert fc.quantile([5.0], 0.9) == 5.0
    with pytest.raises(ValueError):
        fc.quantile([], 0.5)


def test_clean_series_drops_bad_points_and_duplicates():
    pts = [{"date": "2026-01-02", "price": 10}, {"date": "2026-01-01", "price": 9},
           {"date": "2026-01-02", "price": 11}, {"date": "2026-01-03", "price": 0},
           {"date": "2026-01-04", "price": None}, {"date": "2026-01-05", "price": float("nan")}]
    assert fc.clean_series(pts) == [(date(2026, 1, 1), 9.0), (date(2026, 1, 2), 11.0)]


def test_basis_two_trading_days_old_is_still_fresh():
    assert fc.basis_is_fresh(date(2026, 11, 7), date(2026, 11, 9))
    assert not fc.basis_is_fresh(date(2026, 11, 6), date(2026, 11, 9))
    assert fc.basis_is_fresh(date(2026, 11, 4), date(2026, 11, 7))
    doc, reason = fc.build_forecast("usd", walk(end=date(2026, 11, 7)), date(2026, 11, 9), NOW)
    assert reason is None


def test_previous_trading_day_skips_friday():
    assert fc.previous_trading_day(date(2026, 11, 7)) == date(2026, 11, 5)
    assert fc.previous_trading_day(date(2026, 11, 9)) == date(2026, 11, 8)


RSPEC = importlib.util.spec_from_file_location(
    "forecast_report", pathlib.Path(__file__).resolve().parents[1] / "tools" / "forecast_report.py")
rep = importlib.util.module_from_spec(RSPEC)
RSPEC.loader.exec_module(rep)


def test_report_reads_plain_daily_and_lists_every_code(tmp_path, capsys):
    import json
    good = {p["date"]: [None, p["price"]] for p in walk()}
    short = {p["date"]: [None, p["price"]] for p in walk(years=1)}
    (tmp_path / "v1").mkdir()
    (tmp_path / "v1" / "daily.json").write_text(json.dumps({"codes": {"usd": good, "gram": short}}))
    assert rep.main(["--pages", str(tmp_path), "--today", TODAY.isoformat()]) == 0
    out = capsys.readouterr().out
    usd = next(l for l in out.splitlines() if l.startswith("usd"))
    gram = next(l for l in out.splitlines() if l.startswith("gram"))
    assert "PASS" in usd and "withheld:history" in gram


def test_report_fails_cleanly_without_data(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY", raising=False)
    monkeypatch.delenv("GHEYMAT_SIGNING_KEY", raising=False)
    assert rep.main(["--pages", str(tmp_path)]) == 2


def test_coin_forecasts_are_off_by_default():
    assert fc.COIN_FORECASTS_ENABLED is False
    assert fc.COIN_SEALING_ENABLED is False
    written = []
    assert fc.publish_coin_forecasts({}, lambda *a: written.append(a), None, "") == ([], {})
    assert written == []


def test_a_coin_with_no_recorded_close_or_short_history_gets_no_estimate():
    today = fc.date(2026, 1, 3)
    old = [{"date": "2026-01-01", "price": 1.0, "backfill": True}]
    assert fc.coin_forecast("azadi", old, today, "") == (None, "no-recorded-close")
    short = [{"date": "2026-01-02", "price": 1.0}]
    assert fc.coin_forecast("azadi", short, today, "") == (None, "history")
