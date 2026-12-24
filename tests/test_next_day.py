import math
import random
from datetime import UTC, date, datetime, timedelta

import pytest

import day_record as dr
import gheymat_ai
import next_day as nd
import verify_sealed

TUESDAY, WEDNESDAY, THURSDAY = date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)
SATURDAY = date(2026, 12, 26)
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

    def trade(self, day, price=100500, last=(23, 30)):
        for code in CODES:
            doc = self.setdefault(f"v1/intraday/{code}", {"points": []})
            doc["points"] += [{"ts": nd.iso(at(day, *moment)), "sell": price + i}
                              for i, moment in enumerate(((10, 0), (20, 30), last))]


@pytest.fixture
def daily():
    return {"codes": {code: closes(seed, TUESDAY) for seed, code in enumerate(CODES)}}


@pytest.fixture
def store():
    return Store()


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
        "generatedAt": "2026-12-23T20:00:00Z", "basisDate": "2026-12-23", "band": 0.8, "method": "next-day-range-v1"}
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
    (at(THURSDAY + nd.DAY, 12), "2026-12-24"),
    (at(SATURDAY, 12), "2026-12-25"),
])
def test_there_is_no_range_over_a_friday(daily, store, now, basis):
    for day in (WEDNESDAY, THURSDAY):
        store.trade(day, price=100000 + 100 * day.day)
    doc = made(daily, store, now)
    assert (doc["basisDate"], doc["ranges"]) == (basis, {})


def test_ranges_return_after_the_first_open_day(daily, store):
    for day in (WEDNESDAY, THURSDAY, SATURDAY):
        store.trade(day, price=100000 + 100 * day.day)
    assert set(made(daily, store, at(SATURDAY, 23, 30))["ranges"]) == set(CODES)


def test_there_is_no_range_after_a_closed_day(daily, store):
    for code, series in daily["codes"].items():
        series["2026-12-23"] = series["2026-12-22"]
        assert code in CODES
    doc = made(daily, store, at(THURSDAY, 12))
    assert (doc["basisDate"], doc["ranges"]) == ("2026-12-23", {})


@pytest.mark.parametrize(("last", "count"), [((23, 24), 0), ((23, 25), 3)])
def test_a_day_without_its_last_prices_waits(daily, store, last, count):
    store.trade(WEDNESDAY, last=last)
    assert len(made(daily, store, at(THURSDAY, 9))["ranges"]) == count


def test_a_waiting_day_is_made_from_the_archive_and_then_kept(daily, store):
    assert made(daily, store, at(THURSDAY, 9))["ranges"] == {}
    for series in daily["codes"].values():
        series["2026-12-23"] = [None, 100700]
    first = made(daily, store, at(THURSDAY, 10))
    assert set(first["ranges"]) == set(CODES)
    for series in daily["codes"].values():
        series["2026-12-23"] = [None, 100900]
    assert made(daily, store, at(THURSDAY, 11)) == first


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
