import math
import random
from datetime import UTC, date, datetime, timedelta

import pytest

import day_record as dr
import gheymat_ai
import next_day as nd
import verify_sealed

TUESDAY, WEDNESDAY = date(2026, 12, 22), date(2026, 12, 23)
THURSDAY, FRIDAY, SATURDAY = date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 26)
CODES = ("azadi", "emami", "usd")


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=nd.TEHRAN)


def closes(seed, end):
    rng, level, day, out = random.Random(seed), 100000.0, date(2024, 1, 1), {}
    while day <= end:
        level *= math.exp(rng.gauss(0, 0.01))
        out[day.isoformat()] = [None, round(level)]
        day += timedelta(days=1)
    return out


class Store(dict):
    def write(self, logical, doc):
        self[logical] = doc

    def trade(self, day, price=100500, times=((10, 0), (20, 30), (23, 30)), codes=CODES):
        for code in codes:
            doc = self.setdefault(f"v1/intraday/{code}", {"points": []})
            doc["points"] += [{"ts": nd.iso(at(day, *moment)), "sell": price + i} for i, moment in enumerate(times)]


@pytest.fixture
def daily():
    return {"codes": {code: closes(seed, TUESDAY) for seed, code in enumerate(CODES)}}


@pytest.fixture
def store():
    found = Store()
    found.trade(TUESDAY, price=100400)
    return found


def made(daily, store, now):
    lines = []
    nd.publish(daily, store.write, store.get, now, lines.append)
    doc = store[nd.LOGICAL]
    assert lines == [f"ai: next-day ranges {len(doc['ranges'])}"]
    return doc


def test_the_evening_range_starts_from_the_finished_day(daily, store):
    store.trade(WEDNESDAY)
    doc = made(daily, store, at(WEDNESDAY, 23, 30))
    assert {k: v for k, v in doc.items() if k != "ranges"} == {
        "generatedAt": "2026-12-23T20:00:00Z", "basisDate": "2026-12-23", "target": "2026-12-24", "band": 0.8,
        "method": "next-day-range-v1"}
    assert set(doc["ranges"]) == set(CODES)
    assert doc["ranges"]["usd"]["basis"] == 100502
    assert doc["ranges"]["emami"]["basis"] == 100501


def test_the_range_is_the_recorded_one_in_prices(daily, store):
    doc = made(daily, store, at(WEDNESDAY, 12))
    recorded = dr.ranges({code: {d: p for d, (_, p) in series.items()} for code, series in daily["codes"].items()})
    for code, found in doc["ranges"].items():
        low, high = recorded[code]["bands"]["follows"]
        assert found == {"basis": recorded[code]["basis"], "low": round(found["basis"] * math.exp(low), 2),
                         "high": round(found["basis"] * math.exp(high), 2)}
        assert found["low"] < found["basis"] < found["high"]


def test_prices_of_an_unfinished_day_are_not_used(daily, store):
    before = made(daily, Store(), at(WEDNESDAY, 23, 24))
    store.trade(WEDNESDAY, price=150000)
    after = made(daily, store, at(WEDNESDAY, 23, 24))
    assert before == after
    assert after["basisDate"] == "2026-12-22" and after["ranges"]


def test_a_day_is_finished_at_the_last_run():
    assert nd.finished_day(at(WEDNESDAY, 23, 24)) == TUESDAY
    assert nd.finished_day(at(WEDNESDAY, 23, 25)) == WEDNESDAY
    assert nd.finished_day(datetime(2026, 12, 23, 21, 0, tzinfo=UTC)) == WEDNESDAY


@pytest.mark.parametrize(("now", "basis"), [
    (at(THURSDAY, 23, 30), "2026-12-24"),
    (at(FRIDAY, 12), "2026-12-24"),
    (at(SATURDAY, 12), "2026-12-25"),
])
@pytest.mark.parametrize("archived", [False, True])
def test_there_is_no_range_over_a_friday(daily, store, now, basis, archived):
    for day in (WEDNESDAY, THURSDAY, FRIDAY):
        store.trade(day, price=100000 + 100 * day.day)
        for series in daily["codes"].values() if archived else ():
            series[day.isoformat()] = [None, 100000 + 100 * day.day]
    doc = made(daily, store, now)
    assert (doc["basisDate"], doc["ranges"]) == (basis, {})


def test_ranges_return_after_the_first_open_day(daily, store):
    for day in (WEDNESDAY, THURSDAY, FRIDAY, SATURDAY):
        store.trade(day, price=100000 + 100 * day.day)
    assert set(made(daily, store, at(SATURDAY, 23, 30))["ranges"]) == set(CODES)


def test_there_is_no_range_after_a_closed_day_in_the_archive(daily, store):
    for series in daily["codes"].values():
        series["2026-12-23"] = series["2026-12-22"]
    doc = made(daily, store, at(THURSDAY, 12))
    assert (doc["basisDate"], doc["ranges"]) == ("2026-12-23", {})


def test_a_closed_day_is_seen_in_our_own_prices_whatever_the_archive_says(daily, store):
    assert daily["codes"]["emami"]["2026-12-22"][1] != 100401
    store.trade(WEDNESDAY, price=100400)
    assert made(daily, store, at(WEDNESDAY, 23, 30))["ranges"] == {}


def test_a_missed_evening_does_not_make_a_closed_day_look_open(daily):
    store = Store()
    store.trade(TUESDAY, price=100300, times=((10, 0), (16, 59)))
    store.trade(WEDNESDAY, price=100400)
    assert made(daily, store, at(WEDNESDAY, 23, 30))["ranges"] == {}
    for series in daily["codes"].values():
        series["2026-12-23"] = [None, 100700]
    assert set(made(daily, store, at(THURSDAY, 9))["ranges"]) == set(CODES)


def test_one_moving_coin_opens_the_day(daily, store):
    store.trade(WEDNESDAY, price=100400, codes=("usd", "azadi"))
    store.trade(WEDNESDAY, price=100401, codes=("emami",))
    assert set(made(daily, store, at(WEDNESDAY, 23, 30))["ranges"]) == set(CODES)


def test_ranges_are_withdrawn_when_the_archive_shows_a_closed_day(daily, store):
    store.trade(WEDNESDAY)
    assert made(daily, store, at(WEDNESDAY, 23, 30))["ranges"]
    for series in daily["codes"].values():
        series["2026-12-23"] = series["2026-12-22"]
    assert made(daily, store, at(THURSDAY, 9))["ranges"] == {}


@pytest.mark.parametrize(("code", "times", "ready"), [
    ("usd", ((10, 0),), False),
    ("usd", ((10, 0), (22, 59)), False),
    ("usd", ((10, 0), (23, 0)), True),
    ("emami", ((10, 0), (19, 59), (23, 30)), False),
    ("emami", ((10, 0), (20, 0), (23, 30)), True),
    ("emami", ((10, 0), (20, 45)), True),
    ("emami", ((10, 0), (20, 46)), False),
])
def test_a_code_without_its_closing_price_waits_for_the_archive(daily, store, code, times, ready):
    others = {c for c in CODES if c != code}
    store.trade(WEDNESDAY, codes=others)
    store.trade(WEDNESDAY, times=times, codes=(code,))
    night = made(daily, store, at(WEDNESDAY, 23, 30))
    assert set(night["ranges"]) == (set(CODES) if ready else others)
    for series in daily["codes"].values():
        series["2026-12-23"] = [None, 100700]
    morning = made(daily, store, at(THURSDAY, 9))
    assert set(morning["ranges"]) == set(CODES)
    assert {c: morning["ranges"][c] for c in night["ranges"]} == night["ranges"]
    assert morning["ranges"][code]["basis"] == (night["ranges"][code]["basis"] if ready else 100700)
    assert (morning["generatedAt"] == night["generatedAt"]) is ready


def test_a_day_without_any_coin_close_waits(daily, store):
    store.trade(WEDNESDAY, times=((10, 0), (23, 30)))
    assert made(daily, store, at(THURSDAY, 9))["ranges"] == {}


def test_a_new_day_replaces_the_range(daily, store):
    old = made(daily, store, at(WEDNESDAY, 12))
    store.trade(WEDNESDAY)
    new = made(daily, store, at(WEDNESDAY, 23, 30))
    assert (old["basisDate"], new["basisDate"]) == ("2026-12-22", "2026-12-23")


def test_a_code_with_a_short_history_has_no_range(daily, store):
    daily["codes"]["usd"] = dict(list(daily["codes"]["usd"].items())[-100:])
    assert set(made(daily, store, at(WEDNESDAY, 12))["ranges"]) == {"azadi", "emami"}


def test_a_failure_does_not_stop_the_other_documents(daily, monkeypatch):
    lines, store = [], Store()
    monkeypatch.setattr(nd, "publish", lambda *_: 1 / 0)
    gheymat_ai.run_step(daily, store.write, store.get, at(WEDNESDAY, 12), lines.append, env={}, refresh_news=False)
    assert "ai: next-day ranges skipped: ZeroDivisionError" in lines
    assert "v1/ai/brief" in store


def test_the_forecast_step_writes_the_document(daily):
    store = Store()
    gheymat_ai.run_step(daily, store.write, store.get, at(WEDNESDAY, 12), lambda _: None, env={}, refresh_news=False)
    assert set(store[nd.LOGICAL]["ranges"]) == set(CODES)


def test_the_document_is_sealed_and_checked():
    assert "ai/next-day" in verify_sealed.relative_logicals(["ai"], {"usd"})
