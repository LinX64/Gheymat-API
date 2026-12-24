import math
import random
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import gheymat_blend
import gheymat_forecast as fc

START = date(2026, 1, 3)


def day(offset):
    return START + timedelta(days=offset)


def series_of(prices, offsets=None):
    return fc.Series([(day(o), p) for o, p in zip(offsets or range(len(prices)), prices)])


def wander(count, seed=3, step=0.02):
    rng = random.Random(seed)
    price, prices = 100.0, []
    for _ in range(count):
        price *= math.exp(rng.gauss(0, step))
        prices.append(price)
    return prices


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(fc, "MIN_RETURNS_FOR_BAND", 8)
    monkeypatch.setattr(fc, "REGIME_MIN_RETURNS", 4)
    monkeypatch.setattr(fc, "LOOKBACK_DAYS", 25)


def test_the_registered_settings_do_not_drift():
    assert (fc.EWMA_LAMBDA, fc.EWMA_SEED_RETURNS, fc.BLEND_WEIGHT, fc.BLEND_LONG_RETURNS) == (0.94, 30, 0.5, 250)
    assert (fc.REGIME_MIN_RETURNS, fc.TERCILE_LOW, fc.TERCILE_HIGH, fc.MIN_SIGMA) == (100, 1 / 3, 2 / 3, 1e-5)
    assert (fc.HORIZON_DAYS, fc.BAND, fc.Q_LOW, fc.Q_MID, fc.Q_HIGH) == (7, 0.8, 0.1, 0.5, 0.9)
    assert (fc.TARGET_SLACK_DAYS, fc.LOOKBACK_DAYS, fc.MIN_RETURNS_FOR_BAND) == (3, 1095, 260)
    assert (fc.MIN_BACKTEST_WEEKS, fc.RECENT_WEEKS, fc.RECENT_WINDOW_DAYS, fc.MAX_RECENT_GAP_DAYS) == (104, 52, 90, 7)
    assert (fc.COVERAGE_ALL, fc.COVERAGE_RECENT, fc.UNUSUAL_PERCENTILE) == ((0.75, 0.85), (0.70, 0.90), 0.99)
    assert (fc.FRIDAY, fc.MAX_BASIS_TRADING_DAYS, fc.CHALLENGER_SINCE) == (4, 2, date(2026, 12, 5))
    assert (fc.COIN_FORECASTS_ENABLED, fc.COIN_SEALING_ENABLED) == (False, False)


def test_only_positive_finite_prices_stay():
    prices = [0.5, 0, -1, None, float("nan"), float("inf"), 1, 3]
    points = [{"date": day(i).isoformat(), "price": p} for i, p in enumerate(prices)] + [{"date": day(9).isoformat()}]
    assert fc.clean_series(points) == [(day(0), 0.5), (day(6), 1.0), (day(7), 3.0)]


@pytest.mark.parametrize("q, value", [(0, 1), (0.25, 1.75), (0.5, 3), (0.9, 6.8), (1, 8), (1 / 3, 2)])
def test_quantile_between_sorted_values(q, value):
    assert fc.quantile([1, 2, 4, 8], q) == pytest.approx(value)


def test_quantile_of_nothing_is_refused():
    with pytest.raises(ValueError):
        fc.quantile([], 0.5)


def test_regime_limits_belong_to_the_upper_side():
    shares = [0, fc.TERCILE_LOW - 1e-9, fc.TERCILE_LOW, fc.TERCILE_HIGH - 1e-9, fc.TERCILE_HIGH, 1]
    assert [fc.regime_bin(s) for s in shares] == ["low", "low", "mid", "mid", "high", "high"]


@pytest.mark.parametrize("method", ["mix", "mix2", "bogus"])
def test_a_series_refuses_unknown_and_mixed_methods(method):
    series = series_of([1.0, 2.0])
    for read in (series.sigma_for, series.returns_for):
        with pytest.raises(ValueError):
            read(method)


def test_a_series_reads_values_by_day():
    series = series_of([10.0, 11.0, 12.0], [0, 2, 5])
    assert [series.sigma_at(day(o)) for o in (-1, 0, 1, 2, 9)] == [None, *(series.sigma[i] for i in (0, 0, 1, 2))]
    assert series.sigma_at(day(2), "fhs2") == series.sigma_for("fhs2")[1]
    assert series.close_on_or_before(day(-1), day(-5)) is None
    assert series.close_on_or_before(day(0), day(0)) == (day(0), 10.0)
    assert series.close_on_or_before(day(4), day(2)) == (day(2), 11.0)
    assert series.close_on_or_before(day(4), day(3)) is None


def test_blended_sigma_and_returns_are_kept_apart():
    series = series_of(wander(30))
    assert series.sigma_for("fhs") is series.sigma_for() is series.sigma
    assert series.sigma_for("fhs2") is series.sigma_for("fhs2")
    assert series.sigma_for("fhs2") == fc.blended_sigma(series.prices)
    assert series.returns_for("fhs2") == series.horizon_returns("fhs2") != series.returns_for()
    assert series.returns_for("fhs") is series.returns_for("regime") is series.returns_for()


def test_horizon_returns_take_the_last_close_near_the_target(monkeypatch):
    offsets = [0, 1, 2, 5, 8, 9, 16, 20, 24]
    prices = wander(len(offsets))
    series = series_of(prices, offsets)

    def expected(slack):
        rows = []
        for i, offset in enumerate(offsets):
            near = [j for j, other in enumerate(offsets) if offset + 7 - slack <= other <= offset + 7 and other > offset]
            if near:
                rows.append((day(offset), day(offsets[near[-1]]), math.log(prices[near[-1]] / prices[i]), series.sigma[i]))
        return rows

    assert series.horizon_returns() == expected(3)
    assert len(expected(3)) < len(expected(7)) < len(offsets)
    monkeypatch.setattr(fc, "TARGET_SLACK_DAYS", 7)
    assert series.horizon_returns() == expected(7)


def test_sigma_follows_its_recursion():
    prices = wander(45)
    moves = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    variance = sum(m * m for m in moves[:30]) / 30
    expected = [math.sqrt(variance)]
    for move in moves:
        variance = 0.94 * variance + 0.06 * move * move
        expected.append(math.sqrt(variance))
    assert fc.ewma_sigma(prices) == pytest.approx(expected)
    assert fc.ewma_sigma([]) == []
    assert fc.ewma_sigma([5.0]) == [fc.MIN_SIGMA]
    assert fc.ewma_sigma([5.0, 5.0, 5.0]) == [fc.MIN_SIGMA] * 3
    assert fc.ewma_sigma([5.0, 6.0]) == pytest.approx([math.log(1.2)] * 2)


def test_blended_sigma_mixes_the_earlier_mean_square():
    prices = wander(20)
    squares = [math.log(b / a) * math.log(b / a) for a, b in zip(prices, prices[1:])]
    recent = [0.01 * (i + 1) for i in range(20)]
    got = fc.blended_sigma(prices, recent, 0.3, 5)
    for i, sigma in enumerate(recent):
        past = squares[max(0, i - 6):max(0, i - 1)]
        want = math.sqrt(0.7 * sigma * sigma + 0.3 * sum(past) / len(past)) if past else sigma
        assert got[i] == (want if 2 <= i <= 6 else pytest.approx(want))
    assert fc.blended_sigma([5.0] * 4, [0.0] * 4)[2:] == [fc.MIN_SIGMA] * 2
    assert fc.blended_sigma(prices) == fc.blended_sigma(prices, fc.ewma_sigma(prices), 0.5, 250)


def test_regimes_rank_each_sigma_among_the_earlier_ones(small):
    series = series_of([100.0] * 90, [i + i // 6 + 20 * (i // 45) for i in range(90)])
    rng = random.Random(5)
    series.sigma = [rng.randint(1, 5) for _ in range(90)]
    expected = []
    for i, (today, sigma) in enumerate(zip(series.dates, series.sigma)):
        past = [s for d, s in zip(series.dates[:i], series.sigma) if d >= today - timedelta(days=25)]
        share = sum(1 if s < sigma else 0.5 if s == sigma else 0 for s in past) / max(len(past), 1)
        expected.append(fc.regime_bin(share) if len(past) >= 8 else None)
    assert series.regimes() == expected
    assert series.regimes() is series.regimes()
    assert {None, "low", "mid", "high"} == set(expected)
    assert [series.regime_of(d) for d in series.dates] == expected
    assert series.regime_of(series.dates[5] + timedelta(days=1)) == expected[5]
    late = next(i for i in range(11, 90, 6) if expected[i] != expected[i - 1])
    assert series.regime_of(series.dates[late] + timedelta(days=1)) == expected[late]
    assert series.regime_of(day(-1)) is None
    first = series_of([1.0, 2.0], [0, 2])
    first._regimes = ["low", "high"]
    assert first.regime_of(day(1)) == "low"


def rows(count, seed=9):
    rng = random.Random(seed)
    return [(day(i), day(i + 7), rng.gauss(0, 0.03), rng.uniform(0.01, 0.03)) for i in range(count)]


def spread(values, scale=1.0):
    ranked = sorted(values)
    return tuple(fc.quantile(ranked, q) * scale for q in (0.1, 0.5, 0.9))


def test_a_band_uses_finished_returns_inside_the_lookback(small):
    returns = rows(60)
    past = [(r, s) for b, t, r, s in returns if day(15) <= b and t <= day(40)]
    assert len(past) == 19
    assert fc.band_at(returns, day(40), 0.02) == spread([r / s for r, s in past], 0.02)
    assert fc.band_at(returns, day(40), None, "eq") == spread([r for r, _ in past])
    assert fc.band_at(returns, day(40), None) is None
    assert fc.band_at(returns, day(13), 0.02) is None
    assert fc.band_at(returns, day(14), 0.02) == spread([r / s for _, _, r, s in returns[:8]], 0.02)
    for method in ("regime", "mix", "bogus"):
        with pytest.raises(ValueError):
            fc.band_at(returns, day(40), 0.02, method)


def regime_series(states):
    return SimpleNamespace(regime_of=lambda d: states.get(d, "low"))


def test_a_regime_band_keeps_days_like_today(small):
    returns = rows(60)
    past = [(b, r / s) for b, t, r, s in returns if day(15) <= b and t <= day(40)]
    everything = spread([v for _, v in past], 0.02)
    for alike in (4, 3):
        states = {day(40): "high", **{b: "high" for b, _ in past[:alike]}}
        same = spread([v for b, v in past[:alike]], 0.02)
        assert fc.regime_band(regime_series(states), returns, day(40), 0.02) == (same if alike == 4 else everything)
    unknown = {day(40): None, **{b: None for b, _ in past[:9]}}
    assert fc.regime_band(regime_series(unknown), returns, day(40), 0.02) == everything
    assert fc.regime_band(regime_series({}), returns, day(40), None) is None
    assert fc.regime_band(regime_series({}), returns, day(13), 0.02) is None
    assert fc.regime_band(regime_series({}), returns, day(14), 0.02) is not None


def test_a_method_band_is_built_once_and_a_mix_is_the_mean(small):
    series = series_of(wander(60))
    basis = day(50)
    own = {m: fc.method_band(series, basis, m) for m in fc.METHODS}
    for method in ("fhs", "eq", "fhs2"):
        assert own[method] == fc.band_at(series.returns_for(method), basis, series.sigma_at(basis, method), method)
    assert own["regime"] == fc.regime_band(series, series.returns_for(), basis, series.sigma_at(basis))
    assert own["mix"] == tuple((a + b) / 2 for a, b in zip(own["fhs"], own["regime"]))
    assert own["mix2"] == tuple((a + b) / 2 for a, b in zip(own["fhs2"], own["regime"]))
    assert fc.method_band(series, basis, "mix") is own["mix"]
    assert fc.method_band(series, day(3), "mix") is None
    with pytest.raises(ValueError):
        fc.method_band(series, basis, "bogus")


@pytest.mark.parametrize("actual, score", [(8, 30), (10, 10), (15, 10), (20, 10), (23, 40)])
def test_interval_score_charges_misses(actual, score):
    assert fc.interval_score(10, 20, actual) == pytest.approx(score)


@pytest.mark.parametrize("q, actual, loss", [(0.1, 10.5, 0.05), (0.1, 8, 1.8), (0.9, 12, 1.8), (0.9, 10, 0)])
def test_pinball_weighs_each_side(q, actual, loss):
    assert fc.pinball(q, 10, actual) == pytest.approx(loss)


def week(inside=True, err=0.01, naive=0.02, score=0.1):
    return {"inside": inside, "err": err, "naiveErr": naive, "intervalScore": score}


def test_summary_of_weeks():
    assert fc.summarize([]) == {"coverage": 0.0, "meanIntervalScore": None, "medianErr": None, "medianNaiveErr": None, "n": 0}
    weeks = [week(score=0.1), week(False, 0.03, 0.05, 0.2), week(True, 0.04, 0.09, 0.6), week(True, 0.09, 0.1, 0.3)]
    assert fc.summarize(weeks) == pytest.approx(
        {"coverage": 0.75, "meanIntervalScore": 0.3, "medianErr": 0.035, "medianNaiveErr": 0.07, "n": 4})
    assert fc.coverage([]) == 0.0


def test_backtest_walks_back_week_by_week():
    prices = wander(29)
    series = series_of(prices)
    asked = []

    def band(basis, sigma):
        asked.append((basis, sigma))
        return -0.01, 0.002, 0.01

    weeks = fc.backtest(series, [], band_fn=band)
    assert asked == [(day(o), series.sigma[o]) for o in (21, 14, 7)]
    assert [w["basisDate"] for w in weeks] == [day(7), day(14), day(21)]
    for row, offset in zip(weeks, (7, 14, 21)):
        basis, actual = prices[offset], prices[offset + 7]
        low, mid, high = (basis * math.exp(x) for x in (-0.01, 0.002, 0.01))
        assert (row["basis"], row["actual"], row["low"], row["likely"], row["high"]) == (basis, actual, low, mid, high)
        assert row["inside"] is (low <= actual <= high)
        assert row["err"] == pytest.approx(abs(mid - actual) / actual)
        assert row["naiveErr"] == pytest.approx(abs(basis - actual) / actual)
        assert row["intervalScore"] == pytest.approx(fc.interval_score(low, high, actual) / basis)
        losses = fc.pinball(0.1, low, actual) + fc.pinball(0.5, mid, actual) + fc.pinball(0.9, high, actual)
        assert row["pinball"] == pytest.approx(losses / 3 / basis)


def test_backtest_edges():
    flat = series_of([5.0] * 15)
    assert [w["inside"] for w in fc.backtest(flat, [], band_fn=lambda *a: (0.0, 0.0, 0.0))] == [True]
    assert [w["inside"] for w in fc.backtest(flat, [], band_fn=lambda *a: (0.1, 0.1, 0.1))] == [False]
    assert fc.backtest(flat, [], band_fn=lambda *a: None) == []
    assert fc.backtest(series_of([]), []) == []
    late = series_of([5.0, 6.0, 7.0, 8.0, 9.0], [0, 10, 13, 14, 24])
    found = fc.backtest(late, [], band_fn=lambda *a: (0.0, 0.0, 0.0))
    assert [(w["basisDate"], w["actual"]) for w in found] == [(day(10), 8.0)]
    with pytest.raises(ValueError):
        fc.backtest(flat, [], "bogus")
    with pytest.raises(ValueError):
        fc.backtest(flat, [], "mix", lambda *a: None)


def test_backtest_uses_the_band_of_its_method(small):
    series = series_of(wander(60))
    for method in ("fhs", "eq", "fhs2", "regime", "mix"):
        weeks = fc.backtest(series, series.returns_for(None if method == "mix" else method), method)
        assert len(weeks) > 3
        for row in weeks:
            band = fc.method_band(series, row["basisDate"], method)
            assert (row["low"], row["high"]) == (row["basis"] * math.exp(band[0]), row["basis"] * math.exp(band[2]))
    assert fc.backtest(series, [], "fhs2") == fc.backtest(series, series.returns_for("fhs2"), "fhs2")


def test_trading_days_skip_friday():
    friday = date(2026, 11, 6)
    assert [fc.previous_trading_day(friday + timedelta(days=o)) for o in (0, 1, 2)] == [
        date(2026, 11, 5), date(2026, 11, 5), date(2026, 11, 7)]
    assert fc.basis_is_fresh(date(2026, 11, 7), date(2026, 11, 9))
    assert not fc.basis_is_fresh(date(2026, 11, 6), date(2026, 11, 9))


def test_the_widest_recent_gap():
    assert fc.max_recent_gap(series_of([1.0] * 4, [0, 5, 14, 15]), day(17)) == 9
    assert fc.max_recent_gap(series_of([1.0] * 2, [0, 1]), day(17)) == 16
    assert fc.max_recent_gap(series_of([1.0] * 3, [0, 60, 61]), day(90)) == 60
    assert fc.max_recent_gap(series_of([1.0] * 3, [0, 60, 61]), day(91)) == 30
    assert fc.max_recent_gap(series_of([1.0]), day(91)) is None


def skill(count, err, naive):
    return [week(err=err, naive=naive)] * count


@pytest.mark.parametrize("weeks, skilled", [
    ([], False), (skill(60, 1, 2), True), (skill(60, 2, 2), False), (skill(60, 3, 2), False),
    (skill(200, 1, 2) + skill(52, 3, 2), False), (skill(200, 3, 2) + skill(52, 1, 2), False),
    (skill(30, 3, 2) + skill(52, 1, 2), True),
])
def test_skill_needs_both_spans(weeks, skilled):
    assert fc.beats_no_change(weeks) is skilled


def test_the_middle_without_skill_is_the_basis_price():
    assert fc.apply_skill(101, 100, 1, 2, True) == (101, 1)
    assert fc.apply_skill(101, 100, 1, 2, False) == (100, 2)
    assert fc.apply_skill(101, 100, 3, 2, False) == (100, 3)


@pytest.mark.parametrize("value, shown", [(1.23456, 1.23), (1234.567, 1234.57), (0.123456789, 0.123457)])
def test_price_digits(value, shown):
    assert fc.price_digits(value) == shown


def picked(band, **extra):
    return {"band": band, "mape": 1.5, "naive": 2.5, "skilled": True, "suffix": "oil", "signals": ["s"],
            "coverage": 0.8, "weeks": 110, **extra}


@pytest.mark.parametrize("basis, band, widest, kept", [
    (100.0, (-0.1, 0.01, 0.1), 2.0, True),
    (0.5, (-0.1, 0.01, 0.1), 2.0, True),
    (100.0, (0.0, 0.0, 0.0), 1.0, True),
    (100.0, (-0.1, 0.01, 0.1), 1.1, False),
    (100.0, (-0.1, -0.2, 0.1), 2.0, False),
    (100.0, (-0.1, 0.2, 0.1), 2.0, False),
    (100.0, (-1000.0, 0.0, 0.1), 2.0, False),
])
def test_a_signal_forecast_must_stay_in_a_sane_range(monkeypatch, basis, band, widest, kept):
    monkeypatch.setattr(gheymat_blend, "choose", lambda *a: picked(band))
    got = fc.blended_forecast("usd", None, [], None, [], (START, basis), "fhs", widest)
    if not kept:
        assert got is None
        return
    low, likely, high = (basis * math.exp(x) for x in band)
    assert got == {"low": low, "likely": likely, "high": high, "mape": 1.5, "naive": 2.5,
                   "method": "filtered-quantile-v1+oil", "signals": ["s"], "coverage": 0.8, "weeks": 110}


def test_a_signal_forecast_can_be_missing(monkeypatch):
    monkeypatch.setattr(gheymat_blend, "choose", lambda *a: None)
    assert fc.blended_forecast("usd", None, [], None, [], (START, 1.0), "fhs", 2.0) is None
    monkeypatch.setattr(gheymat_blend, "choose", lambda *a: 1 / 0)
    assert fc.blended_forecast("usd", None, [], None, [], (START, 1.0), "fhs", 2.0) is None


def test_an_unusual_week_moved_more_than_almost_all_before():
    move = abs(math.log(110.0 / 100.0))
    past = [(day(2), day(9), -move, 0.01), (day(3), day(10), 9.0, 0.01)]
    for first, known in ((0, True), (3, True), (-1, False)):
        series = series_of([100.0, 110.0], [first, 10])
        assert fc.unusual_move(series, past, day(10), 110.0) is False
        assert fc.unusual_move(series, past, day(10), 111.0) is known
        assert fc.unusual_move(series, past, day(10), 90.0) is known
    assert fc.unusual_move(series_of([100.0, 110.0], [3, 10]), past[1:], day(10), 200.0) is False


def test_a_basis_must_match_be_fresh_and_have_no_gap():
    dates = [0, 1, 2, 9, 10]
    today = day(11)
    basis = (day(10), 5.0)
    close = {"date": day(10).isoformat(), "price": 5.0}
    series = series_of([5.0] * 5, dates)
    assert fc.basis_problem(series, basis, today, None) is None
    assert fc.basis_problem(series, basis, today, close) is None
    assert fc.basis_problem(series, basis, today, {**close, "price": 6.0}) == "basis-mismatch"
    assert fc.basis_problem(series, basis, today, {**close, "date": "2026-01-01"}) == "basis-mismatch"
    assert fc.basis_problem(series, basis, day(16), None) == "basis-stale"
    assert fc.basis_problem(series_of([5.0] * 4, [0, 1, 9, 10]), basis, today, None) == "recent-gap"


def marks(old, recent):
    return [week(i < old) for i in range(100)] + [week(i < recent) for i in range(20)]


@pytest.mark.parametrize("weeks, problem", [
    (marks(80, 16)[:103], "history"), (marks(80, 16)[16:], None),
    (marks(74, 16), None), (marks(73, 16), "calibration"), (marks(86, 16), None), (marks(87, 16), "calibration"),
    (marks(80, 14), None), (marks(80, 13), "calibration-recent"),
    (marks(80, 18), None), (marks(80, 19), "calibration-recent"),
])
def test_past_weeks_must_be_enough_and_calibrated(monkeypatch, weeks, problem):
    monkeypatch.setattr(fc, "RECENT_WEEKS", 20)
    assert fc.backtest_problem(weeks) == problem


def test_the_latest_band_follows_the_method(small):
    series = series_of(wander(60))
    for method in ("fhs", "fhs2", "eq", "regime", "mix"):
        returns = series.returns_for(None if method == "mix" else method)
        assert fc.latest_band(series, returns, day(55), method) == fc.method_band(series, day(55), method)


def test_own_forecast_numbers():
    weeks = [week(err=0.01, naive=0.02), week(False, 0.03, 0.04), week(err=0.02, naive=0.05)]
    got = fc.own_forecast((-0.1, 0.01, 0.2), 50.0, weeks, "eq")
    assert got.pop("signals") == []
    assert got == pytest.approx({
        "low": 50 * math.exp(-0.1), "likely": 50 * math.exp(0.01), "high": 50 * math.exp(0.2), "mape": 2.0,
        "naive": 4.0, "method": "empirical-quantile-v1", "coverage": 2 / 3, "weeks": 3})


FOUND = {"low": 98.7654, "likely": 100.1234, "high": 104.5678, "mape": 1.23456, "naive": 2.34567,
         "method": "m", "signals": ["s"], "coverage": 0.81234, "weeks": 150}


def test_the_forecast_document():
    assert fc.forecast_document("usd", "now", (START, 99.5), FOUND, True) == {
        "code": "usd", "generatedAt": "now", "basis": {"date": "2026-01-03", "price": 99.5}, "horizonDays": 7,
        "target": "2026-01-10", "likely": 100.12, "low": 98.77, "high": 104.57, "band": 0.8, "coverage": 0.812,
        "backtestWeeks": 150, "error": {"mape": 1.23, "naiveMape": 2.35}, "unusual": True, "method": "m",
        "track": [], "signals": ["s"]}


POINTS = [{"date": day(i).isoformat(), "price": p} for i, p in enumerate(wander(40))]


@pytest.fixture
def built(monkeypatch):
    def build(found=None, method="fhs", signal_ctx=None, points=POINTS, band=(0, 0, 0)):
        monkeypatch.setattr(fc, "backtest_problem", lambda weeks: None)
        monkeypatch.setattr(fc, "latest_band", lambda series, returns, basis, m: band if basis == day(39) else None)
        monkeypatch.setattr(fc, "own_forecast", lambda *a: found or FOUND)
        return fc.build_forecast("usd", points, day(40), "now", method=method, signal_ctx=signal_ctx)
    return build


def test_a_built_forecast_starts_from_the_last_close(built):
    doc, reason = built()
    assert reason is None and doc["basis"] == {"date": day(39).isoformat(), "price": POINTS[-1]["price"]}
    assert doc["unusual"] is False and doc["method"] == "m"
    assert built(points=[]) == (None, "no-history")
    assert built(band=None) == (None, "history")
    assert fc.build_forecast("usd", POINTS, day(60), "now") == (None, "basis-stale")


def test_too_few_weeks_stop_the_build():
    assert fc.build_forecast("usd", POINTS, day(40), "now") == (None, "history")


@pytest.mark.parametrize("change, fine", [
    ({}, True), ({"low": 0.5, "likely": 0.5, "high": 0.5}, True), ({"low": 0.0, "likely": 0.0, "high": 0.0}, False),
    ({"low": 101}, False), ({"likely": 105}, False), ({"high": 98.7654 * 9}, False),
])
def test_a_built_forecast_must_be_sane(built, change, fine):
    doc, reason = built({**FOUND, **change})
    assert (doc is not None, reason) == ((True, None) if fine else (False, "sanity"))


def test_the_range_may_be_as_wide_as_the_past_returns(built):
    moves = [r for _, _, r, _ in fc.Series(fc.clean_series(POINTS)).returns_for()]
    widest = math.exp(max(moves) - min(moves))
    edge = {**FOUND, "low": 1.0, "likely": 1.0}
    assert built({**edge, "high": widest})[1] is None
    assert built({**edge, "high": widest + 1e-6})[1] == "sanity"


@pytest.mark.parametrize("method, signal, uses", [
    ("fhs", object(), True), ("eq", object(), True), ("fhs", None, False), ("fhs2", object(), False),
    ("regime", object(), False), ("mix", object(), False),
])
def test_signals_only_reach_the_simple_methods(built, monkeypatch, method, signal, uses):
    asked = []
    monkeypatch.setattr(fc, "blended_forecast", lambda *a: asked.append(a) or {**FOUND, "method": "signal"})
    doc, _ = built(method=method, signal_ctx=signal)
    assert (doc["method"], len(asked)) == (("signal", 1) if uses else ("m", 0))
    monkeypatch.setattr(fc, "blended_forecast", lambda *a: None)
    assert built(method=method, signal_ctx=signal)[0]["method"] == "m"


@pytest.mark.parametrize("method, blended", [("fhs", False), ("fhs2", True), ("mix", False), ("mix2", False)])
def test_the_build_scales_returns_by_its_own_sigma(built, monkeypatch, method, blended):
    seen = []
    monkeypatch.setattr(fc, "backtest", lambda series, returns, m: seen.append((series, returns)) or [])
    built(method=method)
    series, returns = seen[0]
    assert returns is series.returns_for("fhs2" if blended else None)


def test_a_coin_starts_from_its_last_recorded_close(monkeypatch):
    points = [{"date": "2026-01-01", "price": 1.0, "backfill": True}, {"date": "2026-01-03", "price": 3.0},
              {"date": "2026-01-02", "price": 2.0}, {"date": "2026-01-04", "price": 4.0, "backfill": True}]
    monkeypatch.setattr(fc, "build_forecast", lambda *a, history_close: (a, history_close))
    assert fc.coin_forecast("azadi", points, START, "now") == (("azadi", points, START, "now"), points[1])
    assert fc.coin_forecast("azadi", points[:1], START, "now") == (None, "no-recorded-close")


def test_coin_forecasts_are_written_only_when_switched_on(monkeypatch):
    written = {}
    monkeypatch.setattr(fc, "coin_forecast",
                        lambda code, points, *a: ({"points": points}, None) if points else (None, "none"))
    assert fc.publish_coin_forecasts({"emami": [1]}, written.__setitem__, START, "now") == ([], {})
    monkeypatch.setattr(fc, "COIN_FORECASTS_ENABLED", True)
    assert fc.publish_coin_forecasts({"emami": [1]}, written.__setitem__, START, "now") == (
        ["emami"], dict.fromkeys(("azadi", "half", "quarter", "gerami"), "none"))
    assert written == {"v1/ai/forecast/emami": {"points": [1]}}
