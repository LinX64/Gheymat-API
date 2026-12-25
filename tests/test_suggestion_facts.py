import math

import pytest
from suggestion_samples import NOW, found_at

import suggestion_facts as sf
from suggestion_score import DAY, HOUR, RULES, whole_hour


def flat(prices, step=DAY, start=0):
    return {start + i * step: (p, p + 1, p - 1, p, 1.0) for i, p in enumerate(prices)}


def test_averages_and_ranges_by_hand():
    assert sf.ema([1.0, 2.0, 3.0], 3) == 2.25
    assert sf.atr([(10, 11, 9, 10, 1), (10, 12, 10, 11, 1), (15, 16, 15, 15, 1)], 2) == 3.5
    assert sf.rsi([1.0] * 20) == 50.0
    assert sf.rsi([float(i) for i in range(1, 30)]) == 100.0
    assert sf.rsi([10.0, 11.0, 10.0, 11.0, 10.0], 4) == 50.0


def test_a_level_needs_a_turn_and_close_turns_are_joined():
    prices = [10, 11, 12, 15, 12, 11, 10, 7, 10, 11, 12, 15.2, 12, 11, 10]
    rows = list(flat(prices).values())
    assert sf.pivots(rows) == [6, 16, 16.2]
    assert sf.joined([6, 16, 16.2], 0.5) == [(6, 1), (pytest.approx(16.1), 2)]
    levels = sf.key_levels(rows, 10.0, 1.0, 2)
    assert levels == {"support": [{"price": 6, "touches": 1}], "resistance": [{"price": 16.1, "touches": 2}]}


def test_the_usual_move_and_the_range():
    move = sf.usual_move([100.0, 101.0] * 40)
    assert move["days"] == sf.MOVE_DAYS and 0.99 <= move["median_percent"] <= 1.0
    found = found_at()
    facts = sf.build(found)
    band = facts["expected_range"]
    assert band["low"] < facts["price"] < band["high"] and band["hours"] == 24
    assert sf.expected_range(flat([100.0] * 30), 100.0, 2) is None


def test_the_biggest_move_names_its_hours():
    hours = flat([100.0 + i % 2 / 10 for i in range(60)], HOUR)
    hours |= flat([110.0] * 10, HOUR, 60 * HOUR)
    move = sf.biggest_move(hours)
    assert move["to"] - move["from"] == 4 * HOUR and move["change_percent"] > 9 and move["to"] <= 64 * HOUR
    assert sf.biggest_move(flat([100.0] * 60, HOUR))["times_usual"] is None
    assert sf.seen_near([(0, "early"), (9 * HOUR, "near"), (15 * HOUR, "after")], 10 * HOUR, 14 * HOUR) == ["near"]


def test_the_facts_use_only_what_was_known():
    found = found_at()
    facts = sf.build(found)
    assert facts["price_at"] == whole_hour(NOW) and facts["decimals"] == sf.decimals(facts["price"])
    assert set(facts["frames"]) == {"1h", "4h", "1d"}
    assert all(level["price"] < facts["price"] for level in facts["levels"]["support"])
    assert all(level["price"] > facts["price"] for level in facts["levels"]["resistance"])
    assert facts["frames"]["1d"]["atr14"] == facts["atr_day"]
    silent = {t: (*c[:4], 0.0) for t, c in found["days"].items()}
    assert sf.frame_facts(silent, 2)["volume_ratio"] is None


def test_the_size_keeps_the_loss_and_the_account(monkeypatch):
    monkeypatch.setitem(RULES["costs_by_market"], "made up", {"side": 0.01, "sell_per_day": 0.0})
    small = sf.position_size("made up", 1000.0, 1.0, 100.0, 90.0)
    assert small["loss_at_stop"] == pytest.approx(10.0) and not small["limited_by_account"]
    assert small["units"] == pytest.approx(10 / 11.9)
    wide = sf.position_size("made up", 1000.0, 5.0, 100.0, 99.9)
    assert wide["limited_by_account"] and wide["value"] == pytest.approx(1000 / 1.01) and wide["loss_at_stop"] < 50


@pytest.mark.parametrize("closes, below, expected", [
    ([105, 104], True, None), ([101, 100.4, 102], True, True), ([101, 98], True, False), ([101, 100.4], True, False),
    ([99, 99.6, 98], False, True), ([99, 102], False, False)])
def test_a_level_holds_when_price_turns_after_touching_it(closes, below, expected):
    rows = [(c, c + 0.5, c - 0.5, c, 1) for c in closes]
    assert sf.held(rows, 100.0, 2.0, below) is expected


def test_each_part_has_its_own_check():
    found = found_at()
    news = [(NOW - i * 7 * HOUR, str(i)) for i in range(60)]
    out = sf.checks(found, news)
    for kind in ("levels", "other"):
        assert 0 < out["levels"][kind]["held"] <= out["levels"][kind]["reached"]
    ranges = out["ranges"]
    assert ranges["days"] == sf.CHECK_DAYS and 0.7 < ranges["inside"] / ranges["days"] < 0.9
    assert 0.7 < ranges["usual_inside"] / ranges["usual_days"] < 0.9 and ranges["score"] > 0
    assert out["news"]["big"] < out["news"]["other"] and out["news"]["other_with_news"] > 0
    assert out["to"] - out["from"] == 719 * DAY


def test_the_checks_say_zero_when_there_is_nothing_to_check():
    assert sf.check_news({}, [])["big"] == 0
    assert sf.check_ranges(flat([100.0 + math.sin(i) for i in range(70)]))["days"] == 0
