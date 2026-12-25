import pytest
from suggestion_samples import NOW, found_at

import crypto_history
import endpoints
import suggestion_market as sm
from suggestion_score import DAY, HOUR, whole_hour

END = whole_hour(NOW)


def first_rows(times):
    return {"error": [], "result": {"PAIR": [[t, "10", "12", "9", "11", "10.5", "7", 3] for t in times], "last": 1}}


def second_rows(times):
    return {"code": "200000", "data": [[str(t), "10", "11", "12", "9", "7", "70"] for t in times]}


@pytest.mark.parametrize("price, digits", [(98000.0, 1), (4000.0, 2), (200.0, 3), (2.5, 5), (0.00001, 10), (12345678.0, 0)])
def test_the_number_of_decimals_follows_the_price(price, digits):
    assert sm.decimals(price) == digits


@pytest.mark.parametrize("values", [
    (10, 9, 8, 9, 1), (10, 12, 11, 12, 1), (0, 1, 0, 1, 1), (10, 12, 9, 11, -1), (10, float("inf"), 9, 11, 1),
    (10, 12, 9, float("nan"), 1)])
def test_a_candle_that_cannot_be_true_is_left_out(values):
    assert sm.candle(values) is None


@pytest.mark.parametrize("parse, rows", [(sm.parse_first, first_rows), (sm.parse_second, second_rows)])
def test_both_sources_give_the_same_shape_and_only_closed_candles(parse, rows):
    times = [END - 2 * HOUR, END - HOUR, END, END - HOUR + 60]
    assert parse(rows(times), HOUR, NOW) == dict.fromkeys(times[:2], (10.0, 12.0, 9.0, 11.0, 7.0))


@pytest.mark.parametrize("parse", [sm.parse_first, sm.parse_second])
@pytest.mark.parametrize("payload", [None, {}, [], {"error": ["busy"]}, {"code": "400"}, {"result": {"last": 1}, "error": []},
                                     {"code": "200000", "data": [[1]]}, {"error": [], "result": {"PAIR": [["x"]]}}])
def test_a_broken_answer_gives_no_candles(parse, payload):
    assert parse(payload, HOUR, NOW) == {}


def test_the_source_asks_for_hours_days_and_the_second_price(monkeypatch):
    asked = []

    def get(session, url, params):
        asked.append((url, params))
        return second_rows([END - HOUR]) if url == endpoints.CANDLES_DEEP else first_rows([END - HOUR, NOW // DAY * DAY - DAY])

    monkeypatch.setattr(crypto_history, "_get", get)
    found = sm.SOURCES["btc"](None, "btc", NOW)
    assert list(found["hours"])[0] == END - HOUR and list(found["days"]) == [NOW // DAY * DAY - DAY]
    assert found["second"] == {END - HOUR: (10.0, 12.0, 9.0, 11.0, 7.0)}
    assert [p.get("interval") for _, p in asked] == [60, 1440, None]
    assert asked[2][1] == {"type": "1hour", "symbol": "BTC-USDT", "startAt": NOW - 2 * DAY, "endAt": NOW}


def without(name, *times):
    def change(found):
        found[name] = {t: c for t, c in found[name].items() if t not in times}
    return change


def newest_days_gone(count):
    return lambda found: without("days", *sorted(found["days"])[-count:])(found)


def moved_second(hours, share):
    def change(found):
        for t in sorted(found["second"])[-hours:]:
            opened, high, low, close, volume = found["second"][t]
            found["second"][t] = (opened, high, low, close * (1 + share), volume)
    return change


@pytest.mark.parametrize("change, expected", [
    (lambda found: None, None),
    (lambda found: found.update(hours={}), "missing"),
    (lambda found: found.update(second={}), "missing"),
    (without("hours", END - HOUR), None),
    (without("hours", END - HOUR, END - 2 * HOUR), "late"),
    (without("hours", END - 100 * HOUR), "gaps"),
    (without("hours", END - 168 * HOUR), "gaps"),
    (without("hours", END - 169 * HOUR), None),
    (lambda found: found.update(days=sm.newest(found["days"], 399)), "gaps"),
    (lambda found: found.update(days=sm.newest(found["days"], 400)), None),
    (newest_days_gone(1), "days late"),
    (lambda found: without("days", sorted(found["days"])[-5])(found), "gaps"),
    (without("second", END - 3 * HOUR), "late"),
    (moved_second(1, 0.006), "disagree"),
    (moved_second(1, 0.004), None),
    (moved_second(24, 0.004), "disagree"),
    (moved_second(24, 0.002), None),
])
def test_prices_that_are_missing_late_or_different_stop_the_market(change, expected):
    found = found_at()
    change(found)
    assert sm.problem(found, NOW) == expected


def test_only_whole_groups_of_hours_are_joined():
    hours = {t: (t, t + 5, t - 5, t + 1, 2) for t in range(0, 11 * HOUR, HOUR) if t != 5 * HOUR}
    joined = sm.grouped(hours, 4 * HOUR)
    assert joined == {0: (0, 3 * HOUR + 5, -5, 3 * HOUR + 1, 8)}
    assert set(sm.frames({"hours": hours, "days": {}})) == {"1h", "4h", "1d"}
