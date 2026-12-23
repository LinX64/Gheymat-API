import json
import importlib.util
import pathlib

import requests

ROOT = pathlib.Path(__file__).resolve().parents[1] / "tools"
SPEC = importlib.util.spec_from_file_location("crypto_history", ROOT / "crypto_history.py")
ch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ch)

D1, D2, D3 = 1767225600, 1767312000, 1767398400  # 2026-01-01..03 UTC
KRAKEN = {"error": [], "result": {"XXBTZUSD": [[D1, "1", "2", "0.5", "100.123", "1", "1", 1],
                                                [D2, "1", "2", "0.5", "110", "1", "1", 1],
                                                [D3, "1", "2", "0.5", "120", "1", "1", 1]], "last": D3}}
OKX = {"code": "0", "data": [[str(D3 * 1000), "1", "2", "0", "30", "1", "1", "1", "0"],
                             [str(D2 * 1000), "1", "2", "0", "20", "1", "1", "1", "1"],
                             [str(D1 * 1000), "1", "2", "0", "10", "1", "1", "1", "1"]]}
DAILY = {"start": "2018-03-28", "codes": {"usd": {"2026-01-01": [1000, 1010], "2026-01-03": [None, 1030]}}}


def test_parse_kraken_and_okx_skip_unconfirmed():
    assert ch.parse_kraken(KRAKEN) == [("2026-01-01", 100.123), ("2026-01-02", 110.0), ("2026-01-03", 120.0)]
    assert ch.parse_okx(OKX) == [("2026-01-02", 20.0), ("2026-01-01", 10.0)]


def test_parse_garbage_is_empty():
    for bad in (None, {}, [], {"error": ["EQuery"]}, {"result": {"a": [["x"]]}}, {"data": [[1]]}, "x"):
        assert ch.parse_kraken(bad) == [] and ch.parse_okx(bad) == []


def test_usd_quote_rounds_and_drops_today():
    pts = ch.to_points(ch.parse_kraken(KRAKEN), "usd", {}, "2026-01-03")
    assert [p["price"] for p in pts] == [100.12, 110.0]


def test_toman_conversion_skips_missing_usd_date_and_uses_sell_else_buy():
    pts = ch.to_points(ch.parse_kraken(KRAKEN), "toman", DAILY, "2026-02-01")
    assert pts == [{"date": "2026-01-01", "price": 101124.0, "buy": None, "sell": None},
                   {"date": "2026-01-03", "price": 123600.0, "buy": None, "sell": None}]


def test_weekly_points_end_of_week_and_before_cutoff():
    rows = [("2025-12-29", 100.0), ("2026-01-05", 200.0)]
    assert ch.weekly_points(rows, "usd", {}, "2026-01-05") == [{"date": "2026-01-04", "price": 100.0}]


def test_merge_idempotent_existing_wins():
    new = [{"date": "2026-01-01", "price": 1.0}, {"date": "2026-01-02", "price": 2.0}]
    old = [{"date": "2026-01-01", "price": 9.0}]
    once = ch.merge_points(old, new)
    assert once[0]["price"] == 9.0 and len(once) == 2
    assert ch.merge_points(once, new) == once


class Resp:
    def __init__(self, payload, bad=False):
        self.payload, self.bad = payload, bad

    def raise_for_status(self):
        if self.bad:
            raise requests.HTTPError("500")

    def json(self):
        if self.payload is ValueError:
            raise ValueError("x")
        return self.payload


class Sess:
    def __init__(self, resp):
        self.resp, self.calls = resp, 0

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        if params and params.get("interval") == 10080:
            return Resp({"error": [], "result": {"X": [[1766275200, "1", "2", "0.5", "50", "1", "1", 1]]}})
        return self.resp


def test_fetch_failures_are_skipped():
    for resp in (Resp({}, bad=True), Resp(ValueError), Resp({"error": [], "result": {}})):
        assert ch.fetch_kraken(Sess(resp), "XBTUSD", 1440, 0) == []
        assert ch.fetch_okx(Sess(resp), "BNB-USDT", 0) == []


def test_run_writes_matching_schema_and_is_idempotent():
    store = {}
    insts = [{"code": "btc", "kind": "crypto", "quote": "usd"}, {"code": "usd", "kind": "currency", "quote": "toman"}]
    sess = Sess(Resp(KRAKEN))
    load = lambda k: store.get(k)
    write = lambda k, o: store.__setitem__(k, o)
    assert ch.run(sess, insts, DAILY, load, write, today="2026-01-04", pace=0) == 1
    snap = dict(store)
    assert set(store) == {"v1/history/btc", "v1/longhistory/btc"}
    direct = {"code": "usd", "days": 1, "points": [{"date": "d", "price": 1.0, "buy": 1, "sell": 1}]}
    assert set(store["v1/history/btc"]) == set(direct) | {"deep"}
    assert set(store["v1/history/btc"]["points"][0]) == set(direct["points"][0])
    assert store["v1/longhistory/btc"]["source"] == "coarse-archive"
    calls = sess.calls
    assert ch.run(sess, insts, DAILY, load, write, today="2026-01-04", pace=0) == 0
    assert sess.calls == calls and store == snap
    assert ch.run(sess, insts, DAILY, load, write, today="2026-01-09", pace=0) == 1
    assert store["v1/history/btc"]["points"] == snap["v1/history/btc"]["points"]


def test_run_failure_writes_nothing():
    store = {}
    insts = [{"code": "eth", "kind": "crypto", "quote": "toman"}]
    assert ch.run(Sess(Resp({}, bad=True)), insts, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0) == 0
    assert store == {}


def test_new_codes_have_pairs_and_small_prices_keep_precision():
    for code in ("sol", "doge", "ton", "trx", "ada", "link", "dot", "avax", "atom", "xlm", "sui"):
        assert ch.PAIRS[code] == code.upper() + "USD"
    codes = {i["code"] for i in json.loads((ROOT / "instruments.json").read_text())}
    assert set(ch.PAIRS) <= codes
    pts = ch.to_points([("2026-01-02", 0.043652), ("2026-01-03", 150.456)], "usd", DAILY, "2026-01-10")
    assert [p["price"] for p in pts] == [0.043652, 150.46]


def deep_payload(rows):
    return {"code": "200000", "data": [[str(ts), "1", str(close), "1", "1", "1", "1"] for ts, close in rows]}


class DeepSess:
    def __init__(self, deep):
        self.deep, self.deep_calls = deep, 0

    def get(self, url, params=None, timeout=None):
        if url == ch.endpoints.CANDLES_DEEP:
            self.deep_calls += 1
            return self.deep
        if params and params.get("interval") == 10080:
            return Resp({"error": [], "result": {"X": [[D1 - 90 * 86400, "1", "2", "0.5", "50", "1", "1", 1]]}})
        return Resp(KRAKEN)


BTC = [{"code": "btc", "kind": "crypto", "quote": "usd"}]
OLDER = D1 - 86400 * 30


def run_deep(sess, store, today="2026-01-04"):
    return ch.run(sess, BTC, DAILY, store.get, store.__setitem__, today=today, pace=0)


def test_deep_history_adds_older_days_and_trims_the_weekly_file():
    store, sess = {}, DeepSess(Resp(deep_payload([(OLDER, 90), (D1, 100.5), (D2, 110), (D3, 120)])))
    assert run_deep(sess, store) == 1
    dates = [p["date"] for p in store["v1/history/btc"]["points"]]
    assert dates == ["2025-12-02", "2026-01-01", "2026-01-02", "2026-01-03"]
    assert store["v1/history/btc"]["points"][1]["price"] == 100.12
    assert store["v1/history/btc"]["deep"] is True
    assert all(p["date"] < "2025-12-02" for p in store["v1/longhistory/btc"]["points"])
    assert run_deep(sess, store) == 0 and sess.deep_calls == 1


def test_deep_history_that_disagrees_is_not_spliced():
    store, sess = {}, DeepSess(Resp(deep_payload([(OLDER, 9), (D1, 10), (D2, 11), (D3, 12)])))
    run_deep(sess, store)
    assert store["v1/history/btc"]["points"][0]["date"] == "2026-01-01"
    assert store["v1/history/btc"]["deep"] is True


def test_failed_deep_request_waits_for_the_next_daily_refresh():
    store, sess = {}, DeepSess(Resp({}, bad=True))
    run_deep(sess, store)
    assert store["v1/history/btc"]["deep"] is False
    assert run_deep(sess, store) == 0 and sess.deep_calls == 1
    run_deep(sess, store, today="2026-01-09")
    assert sess.deep_calls == 2


def test_tiny_prices_keep_six_significant_digits_and_replace_rounded_ones():
    pts = ch.to_points([("2026-01-02", 0.0000123456789)], "usd", DAILY, "2026-01-10")
    assert pts[0]["price"] == 0.0000123457
    old = [{"date": "2026-01-02", "price": 0.000012}]
    assert ch.sharpen(old, pts)[0]["price"] == 0.0000123457
    assert ch.sharpen([{"date": "2026-01-02", "price": 0.5}], pts)[0]["price"] == 0.5


def test_an_unsupported_pair_counts_as_answered():
    assert ch.parse_deep({"code": "400100", "msg": "Unsupported trading pair"}) == []
    assert ch.parse_deep({"code": "400100", "msg": "Incorrect candlestick type."}) is None
    assert ch.parse_deep({"code": "429000"}) is None


def test_deepening_is_spread_over_runs(monkeypatch):
    monkeypatch.setattr(ch, "DEEP_PER_RUN", 1)
    insts = BTC + [{"code": "sol", "kind": "crypto", "quote": "usd"}]
    store, sess = {}, DeepSess(Resp(deep_payload([])))
    ch.run(sess, insts, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0)
    assert sess.deep_calls == 1 and "deep" not in store["v1/history/sol"]
    ch.run(sess, insts, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0)
    assert sess.deep_calls == 2 and store["v1/history/sol"]["deep"] is True


def test_a_failing_deep_source_is_left_alone_after_two_tries():
    insts = [{"code": c, "kind": "crypto", "quote": "usd"} for c in ("btc", "sol", "ada", "xrp")]
    store, sess = {}, DeepSess(Resp({}, bad=True))
    ch.run(sess, insts, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0)
    assert sess.deep_calls == 2


def test_a_long_history_fully_covered_by_daily_points_is_emptied():
    store = {"v1/longhistory/btc": {"points": [{"date": "2025-12-28", "price": 1.0}]}}
    run_deep(DeepSess(Resp(deep_payload([(D1 - 86400 * 120, 90), (D1, 100.5), (D2, 110)]))), store)
    assert store["v1/longhistory/btc"]["points"] == []


def candle_rows(rows):
    return {"code": "0", "data": [[str(ts * 1000), "1", "2", "0", str(close), "1", "1", "1", "1"] for ts, close in rows]}


FALLBACK = candle_rows([(D3, 120), (D2, 110), (D1, 100)])
EMPTY = {"error": [], "result": {}}


class FallbackSess:
    def __init__(self, fallback, primary=EMPTY):
        self.fallback, self.primary, self.fallback_calls = fallback, primary, []

    def get(self, url, params=None, timeout=None):
        if url == ch.endpoints.CANDLES_SECOND:
            self.fallback_calls.append(params)
            return Resp(self.fallback)
        if url == ch.endpoints.CANDLES_DEEP:
            return Resp(deep_payload([]))
        return Resp(self.primary)


def run_fallback(sess, store, live, insts=BTC):
    return ch.run(sess, insts, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0, live=live)


def stored(*points):
    return {"v1/history/btc": {"points": [{"date": d, "price": p, "buy": None, "sell": None} for d, p in points],
                               "deep": True}}


def test_fallback_fills_an_empty_primary_with_utc_day_candles():
    store, sess = {}, FallbackSess(FALLBACK)
    assert run_fallback(sess, store, {"btc": 125.0}) == 1
    assert [p["price"] for p in store["v1/history/btc"]["points"]] == [100, 110, 120]
    assert [(c["instId"], c["bar"]) for c in sess.fallback_calls] == [("BTC-USDT", "1Dutc")]


def test_fallback_is_not_used_when_the_primary_answers():
    sess = FallbackSess(FALLBACK, primary=KRAKEN)
    assert run_fallback(sess, {}, {"btc": 120.0}) == 1
    assert sess.fallback_calls == []


def test_both_sources_empty_writes_nothing():
    store = {}
    assert run_fallback(FallbackSess({"code": "0", "data": []}), store, {"btc": 120.0}) == 0
    assert store == {}


def test_fallback_that_disagrees_with_stored_points_is_rejected_even_if_live_matches():
    store = stored(("2026-01-01", 10.0), ("2026-01-02", 11.0))
    before = dict(store)
    assert run_fallback(FallbackSess(FALLBACK), store, {"btc": 120.0}) == 0
    assert store == before


def test_fallback_that_agrees_with_stored_points_extends_them():
    store = stored(("2026-01-01", 100.0))
    assert run_fallback(FallbackSess(FALLBACK), store, None) == 1
    assert [p["price"] for p in store["v1/history/btc"]["points"]] == [100.0, 110, 120]


def test_fallback_without_overlap_needs_a_matching_live_price_and_a_recent_close():
    for live in (None, {}, {"btc": 12.0}):
        store = {}
        assert run_fallback(FallbackSess(FALLBACK), store, live) == 0 and store == {}
    assert run_fallback(FallbackSess(candle_rows([(D1, 100)])), {}, {"btc": 100.0}) == 0


def test_fallback_compares_usd_closes_with_the_live_price_for_toman_quotes():
    insts = [{"code": "btc", "kind": "crypto", "quote": "toman"}]
    store = {}
    assert run_fallback(FallbackSess(FALLBACK), store, {"btc": 120.0}, insts) == 1
    assert store["v1/history/btc"]["points"][-1]["price"] == 123600.0


def test_fallback_never_applies_to_usdt():
    sess = FallbackSess(FALLBACK)
    assert run_fallback(sess, {}, {"usdt": 1.0}, [{"code": "usdt", "kind": "crypto", "quote": "usd"}]) == 0
    assert sess.fallback_calls == []


def test_fallback_attempts_are_capped_during_a_full_primary_outage():
    insts = [{"code": c, "kind": "crypto", "quote": "usd"} for c in ("btc", "eth", "sol", "ada", "xrp")]
    sess = FallbackSess({"code": "0", "data": []})
    run_fallback(sess, {}, {}, insts)
    assert len(sess.fallback_calls) == ch.FALLBACK_PER_RUN == 3


def test_later_coins_get_the_fallback_on_a_following_run():
    insts = [{"code": c, "kind": "crypto", "quote": "usd"} for c in ("btc", "eth", "sol", "ada")]

    class Partial(FallbackSess):
        def get(self, url, params=None, timeout=None):
            resp = super().get(url, params, timeout)
            if url == ch.endpoints.CANDLES_SECOND and params["instId"] != "ADA-USDT":
                return Resp({"code": "0", "data": []})
            return resp

    store, sess = {}, Partial(FALLBACK)

    def attempt(start):
        sess.fallback_calls.clear()
        ch.run(sess, insts, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0,
               live={"ada": 120.0}, start=start)
        return [c["instId"] for c in sess.fallback_calls]

    assert attempt(0) == ["BTC-USDT", "ETH-USDT", "SOL-USDT"] and store == {}
    assert attempt(7) == ["ADA-USDT", "BTC-USDT", "ETH-USDT"]
    assert "v1/history/ada" in store


def stored_long():
    return {"v1/longhistory/btc": {"points": [{"date": "2015-01-01", "price": 2.0,
                                               "basis": "observed", "confidence": "unverified"}],
                                   "derived": [], "gaps": []}}


def test_long_document_keeps_the_old_shape_while_the_switch_is_off(monkeypatch):
    monkeypatch.delenv(ch.rebuild_long_history.SWITCH_ENV, raising=False)
    store = stored_long()
    ch.run(Sess(Resp(KRAKEN)), BTC, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0)
    doc = store["v1/longhistory/btc"]
    assert set(doc) == {"code", "days", "points", "source"}
    assert [p["date"] for p in doc["points"]] == ["2015-01-01", "2025-12-27"]
    assert all(set(p) == {"date", "price"} for p in doc["points"])


def test_long_document_labels_weekly_points_and_marks_gaps_when_switched_on(monkeypatch):
    monkeypatch.setenv(ch.rebuild_long_history.SWITCH_ENV, "on")
    store = stored_long()
    ch.run(Sess(Resp(KRAKEN)), BTC, DAILY, store.get, store.__setitem__, today="2026-01-04", pace=0)
    doc = store["v1/longhistory/btc"]
    assert {(p["basis"], p["confidence"]) for p in doc["points"]} == {("observed", "unverified")}
    assert doc["derived"] == []
    assert doc["gaps"] == [{"from": 1978, "to": 2014, "reason": "no-data"},
                           {"from": 2016, "to": 2024, "reason": "no-data"}]
