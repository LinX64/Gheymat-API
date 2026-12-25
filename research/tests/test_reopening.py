import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import reopening as study
import saved_record

DAY = study.DAY
THURSDAY = pd.Timestamp("2024-02-01")


@pytest.fixture(autouse=True)
def fewer_draws(monkeypatch):
    monkeypatch.setattr(study, "DRAWS", 400)


def made(link=0.5, clock=24):
    rng = np.random.default_rng(1)
    span = pd.date_range("2020-10-01", "2025-12-31")
    halves = pd.date_range("2020-09-28", "2026-01-05", freq="30min", tz="UTC")
    world = pd.Series(np.exp(rng.normal(0, 0.003, len(halves)).cumsum()), halves)
    tether = pd.Series(rng.normal(0, 0.01, len(span)).cumsum(), span)
    rests = (span.day_of_week == study.FRIDAY) | (rng.random(len(span)) < 0.04)
    level, last, levels = 0.0, 0, []
    for i, closed in enumerate(rests):
        if not closed:
            level += link * (tether.iloc[max(i - 1, 0)] - tether.iloc[last]) + rng.normal(0, 0.003)
            last = i
        levels.append(level)
    coins = pd.DataFrame({code: np.exp(np.array(levels) + n) for n, code in enumerate(study.COINS)}, span)
    closes = coins.assign(usd=coins.emami, eur=coins.emami)
    daily = coins.assign(usdt=np.exp(tether))
    daily["btc"] = daily.usdt * world.reindex(study.at_local(span, clock)).to_numpy()
    stamps = study.at_local(span, 23)
    return {"closes": closes, "daily": daily, "points": pd.Series(daily.usdt.to_numpy(), stamps)}, world


def rows_of(inputs):
    return study.reopenings(inputs["closes"], inputs["daily"].usdt, study.changed(inputs["closes"][study.COINS]))


def week(prices, **changes):
    days = pd.date_range(THURSDAY - DAY, periods=len(prices))
    closes = pd.DataFrame(dict.fromkeys(study.COINS, prices), days, dtype=float).assign(**changes)
    return closes, pd.Series(np.exp(np.arange(len(days)) * 0.01), days)


@pytest.mark.parametrize("link, passes", [(0.5, True), (0, False)])
def test_a_planted_link_passes_and_no_link_does_not(link, passes):
    inputs, world = made(link)
    found = study.decide(inputs, world, study.counts(inputs)["reopenings"])
    assert found["scored"] and found["passes"] is passes
    assert json.loads(json.dumps(found, default=float))["checks"]["clock"]["hour"] == 24


def test_a_general_rise_alone_does_not_pass():
    inputs, _ = made(0)
    span = inputs["closes"].index
    rise = np.exp(np.arange(len(span)) * 0.01)
    opened = study.changed(inputs["closes"][study.COINS]).to_numpy()
    steps = pd.Series(np.where(opened, rise, np.nan), span).ffill().bfill()
    found = study.study(inputs["closes"].mul(steps, axis=0), pd.Series(rise, span))
    assert found["marks"]["whole"]
    assert not found["marks"]["against the average move"]


def test_the_signal_runs_from_the_last_open_day_to_the_day_before():
    closes, tether = week([1, 1.01, 1.01, 1.01, 1.02])
    found = study.reopenings(closes, tether, study.changed(closes))
    assert set(found.day) == {THURSDAY + 3 * DAY}
    assert found.closed.unique().tolist() == [2]
    assert found.signal.to_numpy() == pytest.approx(0.02)
    assert found.move.to_numpy() == pytest.approx(np.log(1.02 / 1.01))


def test_a_coin_that_changed_on_the_closed_day_starts_there():
    closes, tether = week([1, 1.01, 1.01, 1.02], half=[1, 1.01, 1.015, 1.02])
    found = study.reopenings(closes, tether, study.changed(closes)).set_index("code")
    assert found.signal.half == 0
    assert found.move.half == pytest.approx(np.log(1.02 / 1.015))
    assert found.signal.emami == pytest.approx(0.01)


def test_days_with_missing_inputs_are_left_out():
    closes, tether = week([1, 1.01, 1.01, 1.01, 1.02])
    opened = study.changed(closes)
    friday, saturday = THURSDAY + DAY, THURSDAY + 2 * DAY
    for gone in (THURSDAY, saturday):
        assert study.reopenings(closes, tether.drop(gone), opened).empty
    assert len(study.reopenings(closes, tether.drop(friday), opened)) == len(study.COINS)
    unknown, fine = closes.copy(), closes.copy()
    unknown.loc[saturday], fine.loc[friday] = np.nan, np.nan
    assert study.reopenings(unknown, tether, opened).empty
    assert len(study.reopenings(fine, tether, opened)) == len(study.COINS)


def test_moves_beyond_the_limit_are_left_out():
    closes, tether = week([1, 1.01, 1.01, 1.02], half=[1, 1.01, 1.01, 1.4])
    opened = study.changed(closes)
    assert "half" not in set(study.reopenings(closes, tether, opened).code)
    tether.loc[THURSDAY + DAY:] *= 10
    assert study.reopenings(closes, tether, opened).empty


def test_a_quiet_saturday_counts_only_when_every_saturday_does():
    inputs, _ = made()
    closes, tether = inputs["closes"], inputs["daily"].usdt
    opened = study.changed(closes[study.COINS])
    saturdays = pd.Series(closes.index.day_of_week == 5, closes.index)
    quiet = set(closes.index[saturdays & ~opened & (closes.index >= study.FIRST) & (closes.index <= study.LAST)])
    assert quiet
    assert not quiet & set(study.reopenings(closes, tether, opened).day)
    assert quiet <= set(study.reopenings(closes, tether, opened | saturdays).day)


def test_the_average_move_knows_only_earlier_reopenings():
    rows = rows_of(made()[0])
    average, by_day = study.earlier_average(rows), rows.groupby("day").move.mean()
    assert (average.iloc[:study.EARLIER] == 0).all()
    assert average.iloc[study.EARLIER] == pytest.approx(by_day.iloc[:study.EARLIER].mean())


def test_the_gain_is_also_shown_without_the_week_that_helped_most():
    rows = rows_of(made(0)[0])
    helped = rows.day == rows.day.max()
    rows.loc[helped, ["move", "signal"]] = [2.0, 4.0]
    found = study.score(rows)
    assert found["gain"] > 0 > found["without its best week"]
    assert found["without its best week"] == pytest.approx(study.score(rows[~helped])["gain"])


@pytest.mark.parametrize("clock, holds", [(18, True), (24, True), (29, True), (10, False), (33, False)])
def test_the_clock_of_a_daily_value_is_found(clock, holds):
    inputs, world = made(clock=clock)
    found = study.clock_check(inputs["daily"], world)
    assert found["hour"] == clock
    assert found["holds"] is holds


def test_a_steady_margin_does_not_fail_the_clock_check():
    inputs, world = made()
    inputs["daily"].loc["2022", "btc"] *= 1.02
    found = study.clock_check(inputs["daily"], world)
    assert found["holds"] and found["parts"]["2022"]["hour"] == 24


@pytest.mark.parametrize("days", [-1, 1])
def test_tether_dated_a_day_off_in_one_year_fails_the_clock_check(days):
    inputs, world = made()
    inputs["daily"].loc["2022", "usdt"] = inputs["daily"].usdt.shift(days)
    found = study.clock_check(inputs["daily"], world)
    assert not found["parts"]["2022"]["holds"] and not found["holds"]
    assert found["parts"]["2024"]["holds"]


def test_the_margin_is_the_median_of_the_days_around_and_not_of_the_day():
    days = pd.date_range("2024-01-01", periods=31)
    gap = pd.DataFrame({24: [0.01] * 15 + [0.05] + [0.03] * 15}, days)
    assert study.without_margin(gap)[24][days[15]] == pytest.approx(0.03)


@pytest.mark.parametrize("dates, kept", [(9, False), (10, True)])
def test_a_date_with_too_few_days_around_it_is_left_out(dates, kept):
    days = pd.date_range("2024-01-01", periods=60)
    gap = pd.DataFrame({24: 0.02}, days[[0, *range(16 - dates, 16), 16, 17]])
    assert (days[0] in study.without_margin(gap).index) is kept


def test_the_overlap_needs_near_values_and_enough_dates():
    inputs, _ = made()
    tether, points = inputs["daily"].usdt, inputs["points"]
    assert study.overlap_check(tether, points, 24)["holds"]
    assert not study.overlap_check(tether * 1.01, points, 24)["holds"]
    assert not study.overlap_check(tether.loc[:"2025-11-30"], points, 24)["holds"]


def test_closes_a_day_off_or_equal_fail_the_date_check():
    inputs, _ = made()
    closes, daily = inputs["closes"], inputs["daily"]
    assert study.dates_check(closes, daily)["holds"]
    for days in (-1, 1):
        assert not study.dates_check(closes, daily.shift(days))["holds"]
    flat = daily.copy()
    flat.loc["2023-01-01":"2024-01-01", study.COINS] = 1.0
    still = closes.copy()
    still.loc["2023-01-01":"2024-01-01", study.COINS] = 1.0
    assert not study.dates_check(still, flat)["holds"]


def test_closes_a_day_late_in_one_month_show_in_the_table_by_month():
    inputs, _ = made()
    late = inputs["closes"].copy()
    late.loc["2022-03", study.COINS] = late[study.COINS].shift(1)
    assert study.dates_check(late, inputs["daily"])["holds"]
    table = study.date_table(late, inputs["daily"])
    assert [month for month, near in table["months"].items() if min(near, key=near.get) != 0] == ["2022-03"]
    assert {name for name, near in table["coins"].items() if min(near, key=near.get) != 0} == {
        f"{code} 2022-03" for code in study.COINS}
    assert {day[:7] for day, *_ in table["far"]} <= {"2022-03"}
    assert json.dumps(table)


def test_saved_coins_in_another_unit_show_as_a_year_without_dates():
    inputs, _ = made()
    assert set(study.counts(inputs)["comparable"]) == set(range(2020, 2026))
    inputs["daily"].loc["2022", study.COINS] /= 10
    assert 2022 not in study.counts(inputs)["comparable"]


@pytest.mark.parametrize("broken", ["count", "clock", "points"])
def test_nothing_is_scored_when_a_check_fails(monkeypatch, broken):
    inputs, world = made(clock=10 if broken == "clock" else 24)
    if broken == "points":
        inputs["points"] *= 1.01
    monkeypatch.setattr(study, "study", lambda *_: pytest.fail("scored"))
    found = study.decide(inputs, world, study.counts(inputs)["reopenings"] + (broken == "count"))
    assert found["scored"] is False


def test_the_rehearsal_keeps_the_dates_and_none_of_the_prices():
    inputs, world = made()
    inputs["daily"].loc["2023-05-10":"2023-10-20"] = np.nan
    fake = study.made_up(inputs, world)
    for name in ("closes", "daily"):
        pd.testing.assert_frame_equal(fake[name].isna(), inputs[name].isna())
        assert fake[name].corrwith(inputs[name]).abs().max() < 0.99
    assert study.counts(fake)["years"] == study.counts(inputs)["years"]
    found = study.decide(fake, world, study.counts(fake)["reopenings"])
    assert found["scored"] and not found["passes"]


def test_only_evenly_spaced_and_finished_dates_are_read():
    days = pd.date_range("2024-01-01", periods=8, freq="45D").strftime("%Y-%m-%dT00:00:00Z").tolist()
    stamps = [*days, "2024-02-03T00:00:00Z"]
    assert saved_record.evenly_spaced(stamps) == set(days)
    raw = json.dumps([{"ab": "usdt", "ps": [{"ts": stamp, "sp": 5} for stamp in stamps]}]).encode()
    found = {"daily": {}, "points": {}}
    saved_record.add(found, raw, int(pd.Timestamp(days[-1]).timestamp()) + 25 * 3600)
    assert sorted(found["daily"]["usdt"]) == [day[:10] for day in days[:-1]]
