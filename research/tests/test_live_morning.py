import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import live_morning as study

SATURDAY = pd.Timestamp(study.FIRST, tz=study.ZONE)
CODES = (*study.COINS, study.GOLD, study.TETHER, study.WORLD)


def still(days=3, **levels):
    hours = pd.date_range(SATURDAY - pd.Timedelta("2D"), SATURDAY + pd.Timedelta(days=days), freq="h")
    return pd.DataFrame({code: float(levels.get(code, 100)) for code in CODES}, index=hours)


def step(prices, code, moment, price):
    prices.loc[pd.Timestamp(moment, tz=study.ZONE):, code] = price
    return prices


def market(link, days=100, seed=1):
    rng = np.random.default_rng(seed)
    prices = still(days)
    for code in (study.GOLD, study.TETHER, study.WORLD):
        prices[code] = np.exp(rng.normal(0, 0.004, len(prices)).cumsum())
    signal = np.log(prices[[study.GOLD, study.TETHER, study.WORLD]]).sum(axis=1) / 2
    for day in pd.date_range(SATURDAY - pd.Timedelta("1D"), periods=days):
        since, morning, noon = day - pd.Timedelta("12h"), day + study.MORNING, day + pd.Timedelta("12h")
        for coin in study.COINS:
            moved = link * (signal[morning] - signal[since]) + rng.normal(0, 0.008)
            prices.loc[noon:, coin] = prices[coin][morning] * np.exp(moved)
    return prices


def test_a_coin_follows_half_of_the_three_moves_since_its_last_change():
    prices = step(still(), "emami", "2026-12-25 17:00", 200)
    for code, before, after in ((study.GOLD, 101, 102), (study.TETHER, 100, 103), (study.WORLD, 100, 99)):
        step(step(prices, code, "2026-12-25 16:00", before), code, "2026-12-25 23:00", after)
    step(step(prices, study.GOLD, "2026-12-26 09:00", 150), "emami", "2026-12-26 12:00", 210)
    shift, moved = study.coin_row(prices, "emami", SATURDAY)
    assert shift == pytest.approx(0.2 * np.log(102 / 101 * 1.03 * 0.99) / 2)
    assert moved == pytest.approx(np.log(210 / 200))


def test_gold_follows_the_world_from_ten_in_the_evening_to_eight():
    prices = still()
    for moment, price in (("12-25 21:00", 90), ("12-25 22:00", 100), ("12-26 08:00", 104), ("12-26 09:00", 120)):
        step(prices, study.WORLD, f"2026-{moment}", price)
    for moment, price in (("12-25 23:00", 50), ("12-26 01:00", 60), ("12-26 23:00", 55), ("12-27 01:00", 70)):
        step(prices, study.GOLD, f"2026-{moment}", price)
    assert study.gold_row(prices, SATURDAY) == pytest.approx((0.3 * np.log(1.04), np.log(55 / 50)))


def test_only_days_with_a_coin_change_count_and_no_friday():
    prices = still(9)
    for moment in ("2026-12-26 12:00", "2026-12-28 22:00", "2026-12-30 07:00", "2027-01-01 12:00", "2027-01-02 20:00"):
        step(prices, "half", moment, prices["half"].iloc[-1] + 1)
    assert [f"{day:%m-%d}" for day in study.open_days(prices)] == ["12-26", "01-02"]


def test_a_wrong_unit_does_not_open_a_day():
    assert study.open_days(step(still(), "half", "2026-12-26 12:00", 1000)) == []


def test_a_day_counts_once_the_record_reaches_its_end():
    prices = step(still(), "half", "2026-12-26 12:00", 101)
    assert study.open_days(prices.loc[:"2026-12-26 23:00"]) == []
    assert study.open_days(prices.loc[:"2026-12-27 00:00"]) == [SATURDAY]


def night(day, price, code="half"):
    return {"day": day, "hourlyAll": {code: [["2026-12-26T08:00:00Z", price, 90]]}}


def test_the_earlier_record_counts_and_lost_nights_are_counted():
    kept = study.nights([night("2026-12-26", 100), night("2026-12-29", 105), {"day": "2026-12-27"},
                         {"day": "2026-12-28", "hourlyAll": {}}])
    assert study.recorded(kept)["half"].tolist() == [100] and study.missing(kept) == 2


@pytest.mark.parametrize("sell, price", [(None, 90), (0, 90), (101, 101)])
def test_the_buy_price_stands_in_for_a_missing_sell_price(sell, price):
    assert study.recorded([night("2026-12-26", sell)])["half"].tolist() == [price]


def answers(monkeypatch, rows):
    asked = []

    class Session:
        mount = staticmethod(lambda *_: None)

        def get(self, url, params, timeout):
            asked.append(params)
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": rows})

    monkeypatch.setattr(study.requests, "Session", Session)
    return asked


def test_world_gold_stops_at_the_last_record_and_never_runs_on_nothing(monkeypatch):
    start = int(SATURDAY.timestamp())
    asked = answers(monkeypatch, [[str(start + 3600 * n), "1", str(100 + n)] for n in range(6)])
    found = study.world_gold(SATURDAY, SATURDAY + pd.Timedelta("3h"))
    assert found.tolist() == [100, 101, 102] and found.index[0] == SATURDAY + pd.Timedelta("1h")
    assert asked[0]["startAt"] == start - 3 * 3600
    answers(monkeypatch, [])
    with pytest.raises(ValueError):
        study.world_gold(SATURDAY, SATURDAY + pd.Timedelta("3h"))


def test_only_the_newest_files_are_asked_for():
    asked = []
    http = SimpleNamespace(get=lambda url, params, **_: asked.append(params) or SimpleNamespace(
        raise_for_status=lambda: None))
    hub = study.NewestFiles({"GITHUB_REPOSITORY": "a/b", "GH_TOKEN": "x"}, http)
    hub.get("/actions/artifacts", name="day-record", per_page=100)
    hub.get("https://example.org/file")
    assert asked == [{"name": "day-record", "per_page": 5}, {}]


@pytest.mark.parametrize("change", [
    lambda prices: prices.drop(prices.loc["2026-12-26 05:00":"2026-12-26 08:00"].index),
    lambda prices: prices.assign(usdt=np.nan),
    lambda prices: step(prices, "emami", "2026-12-26 12:00", 260),
    lambda prices: step(prices, "usdt", "2026-12-26 07:00", 1000),
    lambda prices: prices.assign(emami=100.0),
])
def test_a_coin_without_fresh_or_sound_prices_is_left_out(change):
    prices = step(step(still(), "emami", "2026-12-25 17:00", 200), "emami", "2026-12-26 12:00", 210)
    assert len(study.errors([(SATURDAY, study.coin_row(prices, "emami", SATURDAY))])) == 1
    assert study.errors([(SATURDAY, study.coin_row(change(prices.copy()), "emami", SATURDAY))]).empty


def test_a_coin_that_rested_longer_than_five_days_is_left_out():
    prices = step(still(9), "emami", "2026-12-25 17:00", 200)
    rows = [study.coin_row(prices, "emami", SATURDAY + pd.Timedelta(days=n)) for n in range(7)]
    assert [bool(np.isfinite(shift)) for shift, _ in rows] == [True] * 5 + [False] * 2


@pytest.mark.parametrize("link, passes", [(1, True), (0, False)])
def test_a_planted_link_passes_and_no_link_does_not(link, passes):
    found = study.study(market(link))["coins"]
    assert [look["days"] for look in found["looks"]] == [60] and found["openDays"] == 85
    assert (found["looks"][0]["low"] > 0) is passes


def test_a_look_never_changes_when_days_are_added():
    prices = market(1, days=80)
    short = study.study(prices.loc[:SATURDAY + pd.Timedelta("72D")])
    whole = study.study(prices)
    assert whole["coins"]["openDays"] > short["coins"]["openDays"] >= 60
    assert whole["coins"]["looks"] == short["coins"]["looks"] and whole["gold"]["looks"] == short["gold"]["looks"][:1]


def test_the_interval_is_the_usual_one_when_every_day_weighs_the_same():
    gains = np.random.default_rng(3).normal(0.02, 0.05, 12)
    days = pd.DataFrame({"plain": 1.0, "shifted": 1 - np.repeat(gains, 5)})
    usual = study.stats.ttest_1samp(gains, 0).confidence_interval(0.99)
    found = study.verdict(days)
    assert (found["low"], found["high"]) == pytest.approx((usual.low, usual.high))


def run(monkeypatch, tmp_path, problems):
    prices = still()
    stamps = prices.index.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")
    hours = {code: [[stamp, None, 100] for stamp in stamps] for code in (*study.COINS, study.GOLD, study.TETHER)}
    records = [{"day": "2026-12-23"}, *({"day": day, "hourlyAll": hours} for day in ("2026-12-24", "2026-12-26"))]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(study.os, "environ", {"GHEYMAT_STATE_KEY": "x", "GHEYMAT_OWNER_PUBKEY": "y"})
    monkeypatch.setattr(study, "NewestFiles", lambda env: None)
    monkeypatch.setattr(study.day_record, "stored_days", lambda *_: ({}, records, problems))
    monkeypatch.setattr(study, "world_gold", lambda first, last: prices[study.WORLD])
    monkeypatch.setattr(study, "encrypt_report", lambda _, payload: payload)
    study.main()


def test_the_job_prints_counts_and_seals_the_rest(monkeypatch, tmp_path, capsys):
    run(monkeypatch, tmp_path, [])
    assert json.loads(Path("live-morning.bin").read_text()) == dict.fromkeys(("coins", "gold"),
                                                                            {"openDays": 0, "looks": []})
    assert capsys.readouterr().out == (
        "live morning: coins 0 open days, 0 looks, gold 0 open days, 0 looks, 2 nights, 1 missing\n")


def test_an_unreadable_file_stops_the_job(monkeypatch, tmp_path):
    with pytest.raises(SystemExit):
        run(monkeypatch, tmp_path, ["download 1 ReadTimeout"])
    assert not (tmp_path / "live-morning.bin").exists()
