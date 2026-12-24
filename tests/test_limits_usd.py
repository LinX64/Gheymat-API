import threading
from concurrent.futures import wait as real_wait

import usd_ticker as ut
from test_usd_ticker import Resp, payload


class Recorder:
    def __init__(self, body=None):
        self.calls, self.body = [], body if body is not None else {}
        self.lock = threading.Lock()

    def get(self, url, params=None, timeout=None):
        with self.lock:
            self.calls.append((url, timeout))
        return Resp(self.body)


def timeouts(session, url):
    return [t for u, t in session.calls if u == url]


def test_each_source_gets_the_five_second_budget(monkeypatch):
    monkeypatch.setattr(ut.time, "monotonic", lambda: 1000.0)
    session = Recorder(payload({"btc": 100}))
    ut.fetch(session)
    assert 2.0 < timeouts(session, ut.URL)[0] <= 2.5
    for url in (ut.SECOND_URL, ut.THIRD_URL):
        assert 4.0 < timeouts(session, url)[0] <= 5.0


def test_a_spent_budget_never_turns_into_a_long_wait(monkeypatch):
    waited = []

    def patient_wait(futures, timeout):
        waited.append(timeout)
        return real_wait(futures)

    monkeypatch.setattr(ut, "wait", patient_wait)
    monkeypatch.setattr(ut, "TIMEOUT", 0)
    session = Recorder(payload({"btc": 100}))
    ut.fetch(session)
    assert waited == [0]
    assert timeouts(session, ut.URL) == [0]
    assert timeouts(session, ut.SECOND_URL) == [0.05]
    assert timeouts(session, ut.THIRD_URL) == [0.05]


def test_pair_by_pair_retry_stops_exactly_at_the_deadline(monkeypatch):
    unknown = {"error": ["EQuery:Unknown asset pair"]}
    monkeypatch.setattr(ut.time, "monotonic", lambda: 1000.0)
    spent = Recorder(unknown)
    assert ut.primary_prices(spent, 1000.0) == {}
    assert len(spent.calls) == 1
    left = Recorder(unknown)
    ut.primary_prices(left, 1000.5)
    assert len(left.calls) == 1 + len(ut.PAIRS)


def test_two_venues_three_percent_apart_are_still_averaged():
    assert ut.combine([100.0, 103.0], 100.0) == 101.5
    assert ut.combine([100.0, 104.0], 100.0) == 100.0


def test_zero_is_not_a_price_but_is_a_valid_number():
    assert ut.positive(0) is None
    assert ut.positive(0.5) == 0.5
    assert ut.invalid(0) is False
    assert ut.invalid(0.5) is False
    assert ut.invalid(-0.5) is True


def test_checks_answer_with_real_booleans():
    assert ut.unknown_pair(None) is False
    assert ut.invalid("text") is False


def bitcoin(kind="crypto", code="btc"):
    return {"code": code, "kind": kind, "unit": 1, "quote": "usd", "bonbast_key": code, "en": "B", "fa": "B",
            "flag": "B"}


def test_only_bitcoin_falls_back_to_the_ticker_when_no_source_gave_it():
    prices = {"btc": 5.0, "eth": 2.0}
    assert [r["code"] for r in ut.new_rows(prices, [bitcoin()], set())] == ["btc"]
    assert ut.new_rows(prices, [bitcoin()], {"btc"}) == []
    assert ut.new_rows(prices, [bitcoin()]) == []
    assert ut.new_rows(prices, [bitcoin(code="eth")], set()) == []


def test_toman_price_uses_the_usdt_toman_row_only():
    rates = [{"code": "usd", "kind": "currency", "quote": "toman", "price": 7.0},
             {"code": "usdt", "kind": "crypto", "quote": "usd", "price": 9.0},
             {"code": "usdt", "kind": "crypto", "quote": "toman", "price": 1000.0},
             {"code": "btc", "kind": "crypto", "quote": "usd", "price": None}]
    out = ut.annotate(rates, {"btc": 3.0})
    assert out is rates
    assert out[3]["tomanPrice"] == 3000.0


def test_rate_row_has_every_field_in_the_published_order():
    ins = {"code": "sol", "kind": "crypto", "unit": 1, "quote": "usd", "en": "Solana", "fa": "سولانا", "flag": "S",
           "bonbast_key": None}
    row = ut.rate_row(ins, price=150.0)
    assert list(row) == ["code", "kind", "unit", "quote", "buy", "sell", "price", "en", "fa", "flag", "computed",
                         "buyRaw", "sellRaw"]
    assert row["price"] == 150.0 and row["computed"] is False
    assert [row[k] for k in ("buy", "sell", "buyRaw", "sellRaw")] == [None] * 4
