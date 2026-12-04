import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import forecast_eval as fe
import gheymat_blend
import gheymat_forecast as fc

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


def shifting(d):
    return 0.02 if d.year > 2023 else 0.006


@pytest.fixture(scope="module")
def shifted():
    return fc.Series(fc.clean_series(walk(seed=3, vol=shifting)))


DATES = [date(2021, 3, 1), date(2023, 9, 4), date(2025, 6, 2), date(2026, 5, 4)]
COMPOSED = ["regime", "mix", "mix2"]


class Ctx:
    def has(self, signal):
        return True


def test_unknown_and_unsupported_names_raise(shifted):
    d = DATES[0]
    with pytest.raises(ValueError):
        fc.band_at([], d, 0.01, "nope")
    with pytest.raises(ValueError):
        fc.band_at([], d, 0.01, "regime")
    with pytest.raises(ValueError):
        fc.band_at([], d, 0.01, "mix")
    with pytest.raises(ValueError):
        fc.backtest(shifted, [], "nope")
    with pytest.raises(ValueError):
        fc.method_band(shifted, d, "nope")
    with pytest.raises(ValueError):
        shifted.sigma_for("nope")
    with pytest.raises(ValueError):
        shifted.sigma_for("mix")
    with pytest.raises(ValueError):
        shifted.returns_for("nope")
    with pytest.raises(ValueError):
        shifted.returns_for("mix2")
    with pytest.raises(ValueError):
        fc.backtest(shifted, [], "mix", band_fn=lambda b, s: None)
    with pytest.raises(ValueError):
        fc.backtest(shifted, [], "regime", band_fn=lambda b, s: None)


def test_mix_is_component_mean(shifted):
    for d in DATES:
        for mix, base in (("mix", "fhs"), ("mix2", "fhs2")):
            a, b = fc.method_band(shifted, d, base), fc.method_band(shifted, d, "regime")
            assert fc.method_band(shifted, d, mix) == pytest.approx(tuple((x + y) / 2 for x, y in zip(a, b)))
        assert fc.method_band(shifted, d, "mix") != pytest.approx(fc.method_band(shifted, d, "eq"))


def test_regime_band_matches_independent_computation(shifted):
    d = date(2025, 6, 2)
    returns = shifted.horizon_returns()
    earliest = d - timedelta(days=fc.LOOKBACK_DAYS)
    state = fe.regime_bin(fe.sigma_percentile(shifted, d))
    same = []
    for b, t, r, s in returns:
        if t <= d and b >= earliest:
            pct = fe.sigma_percentile(shifted, b)
            if pct is not None and fe.regime_bin(pct) == state:
                same.append(r / s)
    assert len(same) >= fc.REGIME_MIN_RETURNS
    now = shifted.sigma_at(d)
    expected = tuple(fc.quantile(sorted(same), q) * now for q in (fc.Q_LOW, fc.Q_MID, fc.Q_HIGH))
    assert fc.regime_band(shifted, returns, d, now) == pytest.approx(expected)


def test_regime_band_falls_back_to_all_returns(shifted, monkeypatch):
    monkeypatch.setattr(fc, "REGIME_MIN_RETURNS", 10 ** 6)
    d = date(2025, 6, 2)
    assert fc.regime_band(shifted, shifted.horizon_returns(), d, shifted.sigma_at(d)) == pytest.approx(
        fc.method_band(shifted, d, "fhs"))


def test_regime_band_needs_sigma_and_window(shifted):
    assert fc.regime_band(shifted, shifted.horizon_returns(), DATES[0], None) is None
    assert fc.regime_band(shifted, shifted.horizon_returns(), date(2014, 1, 1), 0.01) is None


def test_regimes_match_eval_percentile(shifted):
    got = shifted.regimes()
    assert len(got) == len(shifted.dates)
    seen = set()
    for i, d in enumerate(shifted.dates):
        pct = fe.sigma_percentile(shifted, d)
        if pct is None:
            assert got[i] is None
        else:
            assert got[i] == fe.regime_bin(pct)
            seen.add(got[i])
    assert seen == {"low", "mid", "high"}
    assert shifted.regime_of(shifted.dates[500]) == got[500]
    assert shifted.regime_of(date(1999, 1, 1)) is None
    thursday = next(d for d in shifted.dates[600:] if (d + timedelta(days=1)).weekday() == fc.FRIDAY)
    assert thursday + timedelta(days=1) not in shifted.dates
    assert shifted.regime_of(thursday + timedelta(days=1)) == shifted.regime_of(thursday)


def test_regime_bin_boundaries():
    assert fc.regime_bin(0.0) == "low"
    assert fc.regime_bin(fc.TERCILE_LOW) == "mid"
    assert fc.regime_bin(fc.TERCILE_HIGH) == "high"


@pytest.mark.parametrize("m", ["fhs", "fhs2", "eq"])
def test_method_band_matches_band_at(shifted, m):
    for d in DATES:
        expected = fc.band_at(shifted.horizon_returns(m), d, shifted.sigma_at(d, m), m)
        assert fc.method_band(shifted, d, m) == expected


@pytest.mark.parametrize("m", COMPOSED)
def test_composed_bands_ignore_future_data(m):
    closes = fc.clean_series(walk(seed=3, vol=shifting))
    full = fc.Series(closes)
    for k in (2200, 2800, 3400):
        head = fc.Series(closes[:k])
        d = closes[k - 2][0]
        band = fc.method_band(full, d, m)
        assert band is not None
        assert fc.method_band(head, d, m) == pytest.approx(band)


@pytest.mark.parametrize("m", COMPOSED)
def test_truncation_check_catches_a_forward_peek(m, monkeypatch):
    closes = fc.clean_series(walk(seed=3, vol=shifting))
    honest = fc.Series.regimes

    def peeking(self):
        states = honest(self)
        return states[5:] + [None] * 5

    monkeypatch.setattr(fc.Series, "regimes", peeking)
    for k in (2200, 2800, 3400):
        d = closes[k - 2][0]
        assert fc.method_band(fc.Series(closes[:k]), d, m) != pytest.approx(fc.method_band(fc.Series(closes), d, m))


@pytest.mark.parametrize("m", COMPOSED)
def test_build_forecast_composed(m):
    doc, reason = fc.build_forecast("usd", walk(), TODAY, NOW, method=m)
    assert reason is None
    assert doc["method"] == fc.METHODS[m]
    assert doc["signals"] == []
    assert 0 < doc["low"] <= doc["likely"] <= doc["high"]


def test_composed_never_choose_variants(monkeypatch):
    calls = []

    def choose(*args, **kwargs):
        calls.append(args[0])
        return None

    monkeypatch.setattr(gheymat_blend, "choose", choose)
    for m in COMPOSED:
        doc, reason = fc.build_forecast("usd", walk(), TODAY, NOW, method=m, signal_ctx=Ctx())
        assert reason is None and doc["signals"] == []
    assert calls == []
    fc.build_forecast("usd", walk(), TODAY, NOW, method="fhs", signal_ctx=Ctx())
    assert calls == ["usd"]


def test_blend_helpers_for_composed(shifted):
    assert gheymat_blend.expected_methods(Ctx(), "mix") == {fc.METHODS["mix"]}
    assert gheymat_blend.expected_methods(Ctx(), "mix2") == {fc.METHODS["mix2"]}
    best = gheymat_blend.best_variant("usd", shifted, shifted.horizon_returns(), Ctx(), None, "mix")
    assert best["name"] == "baseline" and best["spec"] is None


def test_published_methods_are_explicit():
    assert fe.PUBLISHED_METHODS == ("fhs", "eq")


def test_switch_rows_many_equals_switch_rows():
    points = walk(seed=3, years=8, vol=shifting)
    ms = list(fc.METHODS)
    assert fe.switch_rows_many(points, ms) == {m: fe.switch_rows(points, m) for m in ms}
    assert fe.switch_rows_many([], ["fhs"]) == {"fhs": None}


def test_switch_rows_keep_the_plain_backtest_rows():
    points = walk(seed=3, years=8, vol=shifting)
    series = fc.Series(fc.clean_series(points))
    for m in ("fhs", "eq", "fhs2"):
        weeks = fc.backtest(series, series.horizon_returns(m), m)
        assert fe.switch_rows(points, m) == [
            {"basisDate": w["basisDate"], "inside": w["inside"], "intervalScore": w["intervalScore"],
             "pct": fe.sigma_percentile(series, w["basisDate"])} for w in weeks]


def test_switch_stats_keys_and_since():
    points = walk(seed=3, years=8, vol=shifting)
    rows = fe.switch_rows_many(points, ["fhs", "mix"])
    default, cand = {"a": rows["fhs"], "b": rows["fhs"]}, {"a": rows["mix"], "b": rows["mix"]}
    plain = fe.switch_stats(default, cand)
    assert set(plain) == {"pre", "holdout", "since", "codesAgree", "codesPaired"}
    assert plain["since"] is None and plain["codesPaired"] == 2
    assert plain["holdout"]["n"] == 2 * fe.SWITCH_HOLDOUT_WEEKS
    since = rows["fhs"][len(rows["fhs"]) // 2]["basisDate"]
    stats = fe.switch_stats(default, cand, since)
    pairs = fe._paired(rows["fhs"], rows["mix"])
    assert stats["since"]["n"] == 2 * sum(1 for a, _ in pairs if a["basisDate"] >= since)
    assert fe.switch_stats(default, cand, date(2100, 1, 1))["since"] is None
    assert fe.switch_stats({}, {})["codesPaired"] == 0
