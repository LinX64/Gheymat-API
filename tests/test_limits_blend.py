import math
import random
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import gheymat_blend as gb
import gheymat_forecast as fc

START = date(2026, 1, 3)
OIL, USD, NEWS = (dict(v) for v in gb.VARIANTS[1:])


def day(offset):
    return START + timedelta(days=offset)


def test_the_registered_settings_do_not_drift():
    assert (gb.INTERVAL_SCORE_MARGIN, gb.VARIANT_WEEKS, gb.SHOCK_QUANTILE, gb.MIN_SHOCK_SAMPLES) == (0.03, 312, 0.75, 30)
    assert (gb.MIN_FIT_SAMPLES, gb.MAX_SCALE, gb.DRIFT_MIN_T, gb.FLAT_PCT, gb.NEWS_LOOKBACK_DAYS) == (250, 1.5, 2.0, 0.5, 7)


@pytest.fixture
def context(monkeypatch):
    calls = []

    def build(marked=104, first="2026-01-03"):
        monkeypatch.setattr(gb.gs, "effective_lag_days", lambda key, obs, on: 2)
        monkeypatch.setattr(gb.gs, "weekly_change", lambda obs, on, lag: calls.append(on) or (obs, on, lag))
        monkeypatch.setattr(gb.na, "marked_days", lambda news: marked)
        monkeypatch.setattr(gb.na, "first_marked_day", lambda news: first)
        monkeypatch.setattr(gb.na, "news_tilt", lambda news, on: calls.append(on) or 0.25)
        return gb.Context({"oil": [1], "usd": [], "other": [2]}, START)
    return build, calls


def test_a_context_keeps_known_filled_signals(context, monkeypatch):
    build, _ = context
    ctx = build()
    assert ctx.obs == {"oil": [1]} and ctx.lags == {"oil": 2}
    assert [ctx.has(s) for s in ("oil", "usd", "other", "news")] == [True, False, False, True]
    assert build(marked=103).has("news") is False
    assert gb.Context(None, START).obs == {}
    monkeypatch.setattr(gb.na, "latest_by_date", lambda records: dict(enumerate(records)))
    assert gb.Context(None, START, ["record"]).news_list == ["record"]


def test_a_feature_is_read_once(context):
    build, calls = context
    ctx = build()
    assert ctx.feature("oil", day(9)) == ([1], day(9), 2) and ctx.feature("oil", day(9)) == ([1], day(9), 2)
    assert ctx.feature("usd", day(9)) is None
    assert ctx.feature("news", day(6)) is None
    assert ctx.feature("news", day(7)) == 25.0
    assert calls == [day(9), day(7)]
    assert build(first=None).feature("news", day(9)) is None


def test_the_summary_adds_recent_coverage():
    row = {"err": 0.1, "naiveErr": 0.2, "intervalScore": 0.3}
    weeks = [{**row, "inside": False}] * 52 + [{**row, "inside": i < 39} for i in range(52)]
    got = gb.summary_of(weeks)
    assert (got["coverage"], got["coverageRecent"], got["n"]) == (0.375, 0.75, 104)


GOOD = {"meanIntervalScore": 0.5, "medianErr": 0.02, "coverage": 0.8, "coverageRecent": 0.8}
BASE = {"meanIntervalScore": 1.0, "medianErr": 0.02}


@pytest.mark.parametrize("base, variant, weeks, reasons", [
    ({}, {}, 104, []), ({}, {}, 103, ["weeks"]),
    ({}, {"coverage": 0.75}, 104, []), ({}, {"coverage": 0.85}, 104, []),
    ({}, {"coverage": 0.749}, 104, ["calibration"]), ({}, {"coverage": 0.851}, 104, ["calibration"]),
    ({}, {"coverageRecent": 0.7}, 104, []), ({}, {"coverageRecent": 0.9}, 104, []),
    ({}, {"coverageRecent": 0.699}, 104, ["calibration-recent"]),
    ({}, {"coverageRecent": 0.901}, 104, ["calibration-recent"]),
    ({"meanIntervalScore": None}, {}, 104, ["no-score"]), ({}, {"meanIntervalScore": None}, 104, ["no-score"]),
    ({"meanIntervalScore": 0}, {}, 104, ["no-score"]), ({"meanIntervalScore": 0.8}, {}, 104, []),
    ({}, {"meanIntervalScore": 0.75}, 104, []), ({}, {"meanIntervalScore": 0.76}, 104, ["margin"]),
    ({"medianErr": None}, {}, 104, ["median-error"]), ({}, {"medianErr": None}, 104, ["median-error"]),
    ({}, {"medianErr": 0.021}, 104, ["median-error"]), ({}, {"medianErr": 0.019}, 104, []),
])
def test_the_gate_names_each_failed_condition(base, variant, weeks, reasons):
    base, variant = {**BASE, **base}, {**GOOD, **variant}
    passed, metrics = gb.gate(base, variant, weeks, 0.25)
    assert (passed, metrics["reasons"]) == (not reasons, reasons)
    scores = base["meanIntervalScore"], variant["meanIntervalScore"]
    assert metrics["improvement"] == (None if "no-score" in reasons else 1 - scores[1] / scores[0])


def test_the_gate_reads_missing_coverage_as_none():
    passed, metrics = gb.gate(BASE, {"meanIntervalScore": 0.5, "medianErr": 0.01}, 104)
    assert not passed and metrics["reasons"] == ["calibration", "calibration-recent"]
    assert (metrics["coverage"], metrics["coverageRecent"], metrics["margin"]) == (0.0, 0.0, 0.03)
    assert (metrics["alignedWeeks"], metrics["medianErr"], metrics["baselineMedianErr"]) == (104, 0.01, 0.02)
    assert (metrics["meanIntervalScore"], metrics["baselineMeanIntervalScore"]) == (0.5, 1.0)


def returns_of(ys, sigma=0.5):
    return [(day(i), day(i + 7), y * sigma, sigma) for i, y in enumerate(ys)]


class Feature:
    def __init__(self, xs, latest=None):
        self.xs, self.latest = xs, latest

    def feature(self, signal, on):
        index = (on - START).days
        return self.xs[index] if index < len(self.xs) else self.latest


def test_the_table_and_its_window(monkeypatch):
    table = gb._table(returns_of([1.0, 2.0, 3.0]), Feature([5, None, 7]), "oil")
    assert table == {"bs": [day(0), day(1), day(2)], "ts": [day(7), day(8), day(9)], "y": [1.0, 2.0, 3.0], "x": [5, None, 7]}
    monkeypatch.setattr(fc, "LOOKBACK_DAYS", 12)
    long = gb._table(returns_of([1.0] * 30), Feature([None if i == 5 else i for i in range(30)]), "oil")
    assert gb._window(long, day(15)) == [3, 4, 6, 7, 8]


def table_of(xs, ys):
    return {"x": xs, "y": ys}


def test_a_volatility_fit(monkeypatch):
    monkeypatch.setattr(gb, "MIN_FIT_SAMPLES", 8)
    monkeypatch.setattr(gb, "MIN_SHOCK_SAMPLES", 2)
    xs, ys = [1, -2, 3, -4, 5, -6, 7, -8, 99], [1, 1, 1, 1, 1, 1, -1.5, 1.5, 99]
    idx = range(8)
    threshold, scale = gb._fit_vol(table_of(xs, ys), idx)
    assert threshold == 6.25
    assert scale == pytest.approx(math.sqrt(2.25 / (10.5 / 8)))
    assert gb._fit_vol(table_of(xs, ys), range(7)) is None
    wild = [1, 1, 1, 1, 1, 1, 30, 30]
    assert gb._fit_vol(table_of(xs, wild), idx) == (6.25, 1.5)
    assert gb._fit_vol(table_of(xs, [1, 1, 1, 1, 1, 1, 1, 1]), idx) is None
    assert gb._fit_vol(table_of(xs, [2, 2, 2, 2, 2, 2, 1, 1]), idx) is None
    assert gb._fit_vol(table_of(xs, [0] * 8), idx) is None
    assert gb._fit_vol(table_of(xs, [0.1] * 6 + [0.2] * 2), idx) is not None
    monkeypatch.setattr(gb, "MIN_SHOCK_SAMPLES", 3)
    assert gb._fit_vol(table_of(xs, ys), idx) is None
    monkeypatch.setattr(gb, "MIN_SHOCK_SAMPLES", 2)
    level = [1, 2, 3, 4, 5, 6, 6, 8, 9]
    monkeypatch.setattr(gb, "SHOCK_QUANTILE", 6 / 7)
    assert gb._fit_vol(table_of(level, ys), idx) is None


def fitted(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    beta = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    resid = sum((y - my - beta * (x - mx)) ** 2 for x, y in zip(xs, ys)) / (n - 2)
    return beta, mx, abs(beta) / math.sqrt(resid / sxx) / math.sqrt(7)


@pytest.mark.parametrize("slope", [1.0, -1.0])
def test_a_drift_fit(monkeypatch, slope):
    monkeypatch.setattr(gb, "MIN_FIT_SAMPLES", 10)
    rng = random.Random(4)
    xs = [float(i * i % 17 + 3) for i in range(12)]
    ys = [slope * x + 2 + rng.gauss(0, 1.5) for x in xs]
    beta, mx, strength = fitted(xs[:10], ys[:10])
    monkeypatch.setattr(gb, "DRIFT_MIN_T", strength * (1 - 1e-9))
    assert gb._fit_drift(table_of(xs, ys), range(10)) == pytest.approx((beta, mx))
    monkeypatch.setattr(gb, "DRIFT_MIN_T", strength * (1 + 1e-9))
    assert gb._fit_drift(table_of(xs, ys), range(10)) is None
    monkeypatch.setattr(gb, "DRIFT_MIN_T", 0.0)
    assert gb._fit_drift(table_of(xs, ys), range(9)) is None


def test_a_drift_at_the_strength_limit_counts(monkeypatch):
    monkeypatch.setattr(gb, "MIN_FIT_SAMPLES", 4)
    monkeypatch.setattr(fc, "HORIZON_DAYS", 4)
    table = table_of([-1, -1, 1, 1], [-3, -5, 4, 4])
    for limit, fit in ((4.0, (4.0, 0.0)), (4.01, None)):
        monkeypatch.setattr(gb, "DRIFT_MIN_T", limit)
        assert gb._fit_drift(table, range(4)) == fit


def test_a_drift_fit_needs_spread_and_noise(monkeypatch):
    monkeypatch.setattr(gb, "MIN_FIT_SAMPLES", 4)
    monkeypatch.setattr(gb, "DRIFT_MIN_T", 0.0)
    assert gb._fit_drift(table_of([2.0] * 4, [1.0, 2.0, 3.0, 5.0]), range(4)) is None
    assert gb._fit_drift(table_of([1.0, 2.0, 3.0, 4.0], [1.0, 2.0, 3.0, 4.0]), range(4)) is None
    small = gb._fit_drift(table_of([0.1, 0.2, 0.3, 0.4], [0.1, 0.25, 0.3, 0.42]), range(4))
    assert small == pytest.approx(fitted([0.1, 0.2, 0.3, 0.4], [0.1, 0.25, 0.3, 0.42])[:2])


def evaluator(monkeypatch, spec, latest, method="fhs", base=(-3.0, 1.0, 2.0)):
    monkeypatch.setattr(fc, "band_at", lambda returns, on, sigma, m: base)
    ys = [1.0, 2.0, 4.0, 3.0]
    return gb._Evaluator(spec, Feature([1.0, 2.0, 3.0, 4.0], latest), returns_of(ys), method, {})


def test_a_base_band_is_built_once(monkeypatch):
    ev = evaluator(monkeypatch, OIL, 5.0)
    assert ev.base(day(20), 0.5) == (-3.0, 1.0, 2.0)
    monkeypatch.setattr(fc, "band_at", lambda *a: None)
    assert ev.base(day(20), 0.5) == (-3.0, 1.0, 2.0) and ev.base(day(21), 0.5) is None


@pytest.mark.parametrize("latest, fit, band, active", [
    (5.0, (4.0, 1.5), (-5.0, 1.0, 2.5), True), (-5.0, (4.0, 1.5), (-5.0, 1.0, 2.5), True),
    (4.0, (4.0, 1.5), (-3.0, 1.0, 2.0), False), (5.0, None, (-3.0, 1.0, 2.0), False),
])
def test_a_shock_widens_the_band_around_its_middle(monkeypatch, latest, fit, band, active):
    monkeypatch.setattr(gb, "_fit_vol", lambda table, idx: fit)
    assert evaluator(monkeypatch, OIL, latest).band(day(20), 0.5) == (band, active, latest)


def test_no_signal_sigma_or_base_means_no_band(monkeypatch):
    monkeypatch.setattr(gb, "_fit_vol", lambda table, idx: (4.0, 1.5))
    assert evaluator(monkeypatch, OIL, None).band(day(20), 0.5) == (None, False, None)
    assert evaluator(monkeypatch, OIL, 5.0).band(day(20), None) == (None, False, 5.0)
    assert evaluator(monkeypatch, OIL, 5.0, base=None).band(day(20), 0.5) == (None, False, 5.0)


def test_a_drift_moves_the_band(monkeypatch):
    monkeypatch.setattr(gb, "_fit_drift", lambda table, idx: (0.5, 2.0))
    band, active, x = evaluator(monkeypatch, USD, 6.0).band(day(20), 0.5)
    left = sorted([1.0 + 0.5, 2.0, 4.0 - 0.5, 3.0 - 1.0])
    assert band == pytest.approx([(fc.quantile(left, q) + 2.0) * 0.5 for q in (0.1, 0.5, 0.9)])
    assert (active, x) == (True, 6.0)
    assert evaluator(monkeypatch, USD, 6.0, "eq").band(day(20), 0.5) == ((-3.0, 1.0, 2.0), False, 6.0)
    monkeypatch.setattr(gb, "_fit_drift", lambda table, idx: None)
    assert evaluator(monkeypatch, USD, 6.0).band(day(20), 0.5) == ((-3.0, 1.0, 2.0), False, 6.0)


def rows(*offsets):
    return [{"basisDate": day(o)} for o in offsets]


def test_weeks_are_compared_on_shared_days():
    assert gb._aligned(rows(1, 2, 3), rows(2, 3, 4)) == (rows(2, 3), rows(2, 3))


LONG = (day(0), day(3000))
BASELINE = {"name": "baseline", "spec": None}


@pytest.fixture
def variants(monkeypatch):
    seen = {"bands": []}

    def build(scores, method="fhs", dates=LONG, has=lambda s: True, weeks=None):
        def backtest(series, returns, m, band_fn=None):
            if band_fn is None:
                return rows(1, 2)
            seen["bands"].append([band_fn(day(o), 0.5) for o in (815, 816)])
            return rows(2, 3)

        left = iter(scores)
        monkeypatch.setattr(fc, "backtest", backtest)
        monkeypatch.setattr(gb, "summary_of", lambda weeks: weeks)
        monkeypatch.setattr(gb, "gate", lambda base, var, count, *a: next(left)(base, var, count))
        monkeypatch.setattr(gb._Evaluator, "band", lambda self, on, sigma: (self.spec["name"], True, 1))
        ctx = SimpleNamespace(has=has, feature=lambda signal, on: None)
        return gb.best_variant("usd", SimpleNamespace(dates=list(dates)), [], ctx, weeks, method)
    return build, seen


def score(value, passed=True):
    return lambda base, var, count: (passed, {"meanIntervalScore": value, "seen": (base, var, count)})


@pytest.mark.parametrize("scores, name", [
    ((3, 2, 1), "news"), ((1, 2, 3), "oil"), ((2, 1, 1), "usd"),
])
def test_the_best_passing_variant_wins(variants, scores, name):
    build, seen = variants
    got = build([score(s) for s in scores])
    assert got["spec"]["suffix"] == name and got["name"] == got["spec"]["name"]
    assert (got["weeks"], got["baselineWeeks"]) == (rows(2), rows(2))
    assert got["metrics"]["seen"] == (rows(2), rows(2), 1)
    assert list(got["report"]) == [OIL["name"], USD["name"], NEWS["name"]]
    assert seen["bands"] == [[None, spec["name"]] for spec in (OIL, USD, NEWS)]


def test_no_variant_is_chosen_without_a_pass_or_a_signal(variants):
    build, _ = variants
    failed = build([score(1, False)] * 3)
    assert {k: failed[k] for k in BASELINE} == BASELINE and len(failed["report"]) == 3
    absent = build([], has=lambda s: False)
    assert absent == {**BASELINE, "report": {s["name"]: {"reasons": ["no-signal"]} for s in (OIL, USD, NEWS)}}
    assert build([], method="mix") == build([], dates=()) == {**BASELINE, "report": {}}
    assert gb.best_variant("usd", SimpleNamespace(dates=[day(0)]), [], None) == {**BASELINE, "report": {}}


def test_given_baseline_weeks_are_used(variants):
    build, _ = variants
    assert build([score(1)] * 3, weeks=rows(3))["baselineWeeks"] == rows(3)


@pytest.mark.parametrize("change, shown, trend, word, fa", [
    (1.26, 1.3, "up", "+1.3%", "۱٫۳٪ افزایش"), (0.6, 0.6, "up", "+0.6%", "۰٫۶٪ افزایش"),
    (0.5, 0.5, "flat", "+0.5%", "۰٫۵٪ افزایش"), (0.0, 0.0, "flat", "+0.0%", "۰٫۰٪ افزایش"),
    (-0.5, -0.5, "flat", "-0.5%", "۰٫۵٪ کاهش"), (-0.6, -0.6, "down", "-0.6%", "۰٫۶٪ کاهش"),
])
def test_a_signal_entry(change, shown, trend, word, fa):
    got = gb.signal_entry(OIL, change)
    assert (got["key"], got["trend"], got["change"]) == ("oil", trend, shown)
    assert got["reason"] == {"en": f"Brent {word} this week", "fa": f"برنت این هفته {fa} یافت"}
    news = gb.signal_entry(NEWS, change)
    assert news["reason"]["en"] == f"News tilt {word} toward a higher dollar"
    size, side = fa.split("٪ ")
    assert news["reason"]["fa"] == f"تمایل خبرها {size}٪ به سمت {side} دلار"


def test_a_tiny_fall_is_shown_as_plain_zero():
    got = gb.signal_entry(OIL, -0.04)
    assert str(got["change"]) == "0.0" and got["reason"]["en"] == "Brent +0.0% this week"


def chosen(monkeypatch, band=((1, 2, 3), True, 1.26), spec=OIL):
    weeks = [{"inside": i < 3, "err": 0.01, "naiveErr": 0.02, "intervalScore": 1.0} for i in range(4)]
    best = {"name": "n", "spec": spec, "weeks": weeks, "metrics": {"m": 1},
            "evaluator": SimpleNamespace(band=lambda on, sigma: band)}
    monkeypatch.setattr(gb, "best_variant", lambda *a: best)
    return gb.choose("usd", SimpleNamespace(sigma_at=lambda on: 0.5), [], None, [], START)


def test_a_choice_reports_the_variant(monkeypatch):
    assert chosen(monkeypatch) == {
        "name": "n", "suffix": "oil", "band": (1, 2, 3), "coverage": 0.75, "weeks": 4, "mape": 1.0, "naive": 2.0,
        "skilled": True, "signals": [gb.signal_entry(OIL, 1.26)], "metrics": {"m": 1}}


@pytest.mark.parametrize("band", [(None, True, 1.0), ((1, 2, 3), False, 1.0), ((1, 2, 3), True, None)])
def test_a_choice_needs_an_active_band(monkeypatch, band):
    assert chosen(monkeypatch, band) is None


def test_a_baseline_is_not_a_choice(monkeypatch):
    assert chosen(monkeypatch, spec=None) is None


def test_method_names():
    assert gb.method_name("fhs", "oil") == "filtered-quantile-v1+oil"
    assert gb.method_name("fhs", None) == "filtered-quantile-v1"
    only_oil = SimpleNamespace(has=lambda s: s == "oil")
    assert gb.expected_methods(only_oil) == {"filtered-quantile-v1", "filtered-quantile-v1+oil"}
    assert gb.expected_methods(None) == {"filtered-quantile-v1"}
    assert gb.expected_methods(only_oil, "mix") == {"blended-quantile-v1"}
