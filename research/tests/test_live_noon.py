import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import live_noon as noon
import test_live_morning as first

base, SATURDAY = noon.base, first.SATURDAY


def rested(**changes):
    prices = first.step(first.still(), "emami", "2026-12-25 17:00", 200)
    first.step(prices, base.WORLD, "2026-12-25 23:00", 103)
    for hour, price in changes.items():
        first.step(prices, "emami", f"2026-12-26 {hour[1:]}:00", price)
    return prices


def test_the_shift_is_the_first_tests_and_the_target_is_the_price_at_noon():
    prices = rested(h11=205, h12=210, h13=220)
    shift, moved = noon.noon_row(prices, "emami", SATURDAY)
    assert shift == base.coin_row(prices, "emami", SATURDAY)[0] == pytest.approx(0.1 * np.log(1.03))
    assert moved == pytest.approx(np.log(210 / 200))


def test_a_coin_that_moves_only_after_noon_counts_and_the_forecast_loses():
    found = noon.scored(rested(h13=210))
    assert found.index.tolist() == [SATURDAY]
    assert found.plain.tolist() == [0] and found.shifted.tolist() == pytest.approx([0.1 * np.log(1.03)])


def test_a_coin_without_a_price_near_noon_is_left_out():
    prices = rested(h13=210)
    prices.loc["2026-12-26 09:00":"2026-12-26 12:00", "emami"] = np.nan
    assert base.open_days(prices) == [SATURDAY] and noon.scored(prices).empty


def test_a_wrong_unit_at_noon_is_left_out():
    assert noon.scored(rested(h12=2000, h13=210)).empty


def test_a_missing_evening_price_does_not_leave_a_coin_out():
    prices = first.step(rested(h12=210), "half", "2026-12-26 12:00", 101)
    prices.loc["2026-12-26 17:00":"2026-12-26 21:00", "emami"] = np.nan
    assert noon.scored(prices).plain.tolist() == pytest.approx([np.log(210 / 200)])


def test_a_coin_that_rested_longer_than_five_days_is_left_out():
    prices = first.step(first.still(9), "emami", "2026-12-25 17:00", 200)
    first.step(prices, "emami", "2027-01-02 11:00", 210)
    assert base.open_days(prices) == [SATURDAY + 7 * base.MIDNIGHT] and noon.scored(prices).empty


def test_a_rest_of_exactly_five_days_counts():
    prices = first.step(first.still(9), "emami", "2026-12-28 08:00", 200)
    first.step(prices, "emami", "2027-01-02 11:00", 210)
    assert noon.scored(prices).plain.tolist() == pytest.approx([np.log(210 / 200)])


def test_a_price_exactly_three_hours_old_at_noon_counts():
    prices = rested(h13=210)
    prices.loc["2026-12-26 10:00":"2026-12-26 12:00", "emami"] = np.nan
    assert noon.scored(prices).plain.tolist() == [0]


@pytest.mark.parametrize("link, passes", [(1, True), (0, False)])
def test_when_every_change_comes_by_noon_both_tests_agree(link, passes):
    prices = first.market(link, days=140)
    found = noon.study(prices)["noon"]
    assert found == base.study(prices)["coins"] and [look["days"] for look in found["looks"]] == [60, 120]
    assert (found["looks"][0]["low"] > 0) is passes


def test_the_job_prints_counts_and_seals_the_rest(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(base, "study", base.study)
    first.run(monkeypatch, tmp_path, [])
    capsys.readouterr()
    noon.main()
    assert [path.name for path in tmp_path.iterdir()] == ["live-noon.bin"]
    assert json.loads(Path("live-noon.bin").read_text()) == {"noon": {"openDays": 0, "looks": []}}
    assert capsys.readouterr().out == "live morning: noon 0 open days, 0 looks, 2 nights, 1 missing\n"
