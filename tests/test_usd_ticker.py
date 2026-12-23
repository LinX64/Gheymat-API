import json
import pathlib
import sys
import threading
import time

import pytest
import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import usd_ticker as ut

INSTRUMENTS = json.loads((pathlib.Path(__file__).resolve().parents[1] / "tools" / "instruments.json").read_text(encoding="utf-8"))
NEW_CRYPTO = ["sol", "doge", "ton", "trx", "ada", "link", "dot", "avax", "atom", "xlm", "sui"]
NEW_FIAT = ["gel", "uzs", "tjs", "kzt", "php", "vnd", "pkr", "bdt", "ron", "bgn", "isk", "brl", "ars"]


def payload(prices):
    return {"error": [], "result": {ut.PAIRS[c][1]: {"c": [str(p), "1.0"]} for c, p in prices.items()}}


class Resp:
    def __init__(self, body, bad=False):
        self.body, self.bad = body, bad

    def raise_for_status(self):
        if self.bad:
            raise requests.HTTPError("500")

    def json(self):
        if self.body is ValueError:
            raise ValueError("x")
        return self.body


class Sess:
    def __init__(self, resp):
        self.resp, self.args = resp, None

    def get(self, url, params=None, timeout=None):
        self.args = (params, timeout)
        return self.resp


def test_new_crypto_and_fiat_rows_are_in_the_instrument_table():
    by = {i["code"]: i for i in INSTRUMENTS}
    for code in NEW_CRYPTO:
        i = by[code]
        assert (i["kind"], i["quote"], i["bonbast_key"], i["unit"]) == ("crypto", "usd", None, 1) and not i.get("computed")
        assert i["en"] and i["fa"] and i["flag"] and code in ut.PAIRS
    for code in NEW_FIAT:
        i = by[code]
        assert (i["kind"], i["quote"], i["bonbast_key"]) == ("currency", "toman", code.upper()) and i["computed"]
        assert i["en"] and i["fa"] and i["flag"]
    assert by["uzs"]["unit"] == by["vnd"]["unit"] == 100
    assert len({i["code"] for i in INSTRUMENTS}) == len(INSTRUMENTS)


def test_every_keyless_usd_crypto_row_has_a_pair():
    rows = {i["code"] for i in INSTRUMENTS if i["kind"] == "crypto" and i["quote"] == "usd" and i["bonbast_key"] is None}
    assert rows <= set(ut.PAIRS)


def test_every_priced_code_is_a_crypto_row():
    kinds = {i["code"]: i["kind"] for i in INSTRUMENTS}
    assert all(kinds[c] == "crypto" for c in ut.PAIRS)


def test_parse_maps_renamed_aliases_and_drops_bad_values():
    body = payload({"btc": 80000, "doge": 0.2, "xlm": 0.1})
    body["result"][ut.PAIRS["eth"][1]] = {"c": ["nan", "1"]}
    body["result"][ut.PAIRS["sol"][1]] = {"c": ["0", "1"]}
    body["result"][ut.PAIRS["ada"][1]] = {"c": []}
    assert ut.parse(body) == {"btc": 80000.0, "doge": 0.2, "xlm": 0.1}
    assert ut.parse({"error": ["x"], "result": {}}) == {} and ut.parse(None) == {} and ut.parse({}) == {}


def second_body(prices):
    return {"data": {"ticker": [{"symbol": f"{c.upper()}-USDT", "last": str(p)} for c, p in prices.items()]}}


def third_body(prices):
    return [{"currency_pair": f"{c.upper()}_USDT", "last": str(p)} for c, p in prices.items()]


class Router:
    def __init__(self, primary=None, second=None, third=None):
        self.bodies = {ut.URL: primary, ut.SECOND_URL: second, ut.THIRD_URL: third}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        body = self.bodies[url]
        if isinstance(body, Exception):
            raise body
        return body if isinstance(body, Resp) else Resp(body)


DOWN = requests.ConnectionError("down")


def test_second_and_third_parsers_read_usdt_pairs_and_drop_bad_values():
    rows = {"btc": 80000, "shib": 0.000003, "usdt": 1.0, "eth": "nan", "sol": 0}
    for parser, body in ((ut.parse_second, second_body(rows)), (ut.parse_third, third_body(rows))):
        assert parser(body) == {"btc": 80000.0, "shib": 0.000003}
    for bad in (None, {}, [], {"data": {}}, [{"x": 1}], "x"):
        assert ut.parse_second(bad) == {} and ut.parse_third(bad) == {}


def test_combine_rules():
    assert ut.combine([1.0, 2.0, 1.5], 1.0) == 1.5
    assert ut.combine([100.0, 102.0], 100.0) == 101.0
    assert ut.combine([100.0, 110.0], 100.0) == 100.0
    assert ut.combine([100.0, 110.0], None) is None
    assert ut.combine([100.0, 102.0], None) == 101.0
    assert ut.combine([7.0], 7.0) == 7.0
    assert ut.combine([], None) is None


def test_three_sources_take_the_median_and_log_one_neutral_line(capsys):
    sess = Router(payload({"btc": 100}), second_body({"btc": 120}), third_body({"btc": 110}))
    assert ut.fetch(sess) == {"btc": 110.0}
    assert capsys.readouterr().err == "usd-ticker: 3/3 sources, 1 codes\n"
    assert len(sess.calls) == 3 and all(t <= ut.TIMEOUT for _, _, t in sess.calls)


def test_usdt_quoted_prices_convert_through_the_usd_tether_price():
    sess = Router(payload({"usdt": 0.99}), second_body({"btc": 100, "usdt": 5}), third_body({"btc": 100}))
    prices = ut.fetch(sess)
    assert prices == {"usdt": 0.99, "btc": pytest.approx(99.0)}


def test_usdt_quoted_prices_use_one_without_a_tether_price():
    prices = ut.fetch(Router(payload({}), second_body({"btc": 100}), third_body({"btc": 101})))
    assert prices == {"btc": 100.5}


@pytest.mark.parametrize("down", ["primary", "second", "third"])
def test_one_source_down_keeps_the_rows(down, capsys):
    bodies = {"primary": payload({"btc": 100}), "second": second_body({"btc": 101}), "third": third_body({"btc": 100})}
    bodies[down] = DOWN
    prices = ut.fetch(Router(**bodies))
    assert set(prices) == {"btc"} and 99 < prices["btc"] < 102
    assert capsys.readouterr().err == "usd-ticker: 2/3 sources, 1 codes\n"


def test_one_source_alone_is_used():
    assert ut.fetch(Router(DOWN, second_body({"eth": 9}), DOWN)) == {"eth": 9.0}


def test_all_sources_down_or_empty_returns_nothing(capsys):
    assert ut.fetch(Router(DOWN, DOWN, DOWN)) == {}
    assert ut.fetch(Router(Resp({}, bad=True), Resp(ValueError), {"error": [], "result": {}})) == {}
    assert capsys.readouterr().err == "usd-ticker: unavailable\n" * 2


def test_far_apart_pair_prefers_the_primary_over_a_venue():
    assert ut.fetch(Router(payload({"btc": 100}), second_body({"btc": 150}), DOWN)) == {"btc": 100.0}


def test_far_apart_venues_without_a_primary_give_no_price():
    assert ut.fetch(Router(DOWN, second_body({"btc": 100, "eth": 9}), third_body({"btc": 150, "eth": 9}))) == {"eth": 9.0}


def test_a_slow_source_misses_without_blocking_past_the_budget(monkeypatch):
    monkeypatch.setattr(ut, "TIMEOUT", 0.3)
    release = threading.Event()

    class Slow(Router):
        def get(self, url, params=None, timeout=None):
            if url == ut.THIRD_URL:
                release.wait(5)
            return super().get(url, params, timeout)

    started = time.monotonic()
    try:
        prices = ut.fetch(Slow(payload({"btc": 100}), second_body({"btc": 101}), third_body({"btc": 100})))
    finally:
        release.set()
    assert time.monotonic() - started < 2 and prices == {"btc": 100.5}


def test_each_call_gets_the_time_left(monkeypatch):
    sess = Router(payload({"btc": 100}), second_body({"btc": 100}), third_body({"btc": 100}))
    monkeypatch.setattr(ut, "TIMEOUT", 2)
    ut.fetch(sess)
    assert all(0 < t <= 2 for _, _, t in sess.calls)


def test_transport_failure_returns_empty():
    class Down:
        def get(self, *a, **k):
            raise requests.ConnectionError("x")

    assert ut.fetch(Down()) == {}


def test_new_rows_only_for_priced_usd_crypto_without_a_source_key():
    rows = ut.new_rows({"btc": 1.0, "sol": 150.0, "eth": 3000.0}, INSTRUMENTS)
    assert [r["code"] for r in rows] == ["sol"]
    r = rows[0]
    assert (r["price"], r["buy"], r["sell"], r["quote"], r["computed"]) == (150.0, None, None, "usd", False)


def test_annotate_adds_usd_everywhere_and_toman_only_on_usd_quoted_rows():
    rates = [
        {"code": "usdt", "kind": "crypto", "quote": "toman", "price": 100000.0},
        {"code": "eth", "kind": "crypto", "quote": "toman", "price": 5.0},
        {"code": "btc", "kind": "crypto", "quote": "usd", "price": 80000.0},
        {"code": "sol", "kind": "crypto", "quote": "usd", "price": 150.0},
        {"code": "ada", "kind": "crypto", "quote": "usd", "price": 0.5},
        {"code": "usd", "kind": "currency", "quote": "toman", "price": None},
    ]
    ut.annotate(rates, {"usdt": 1.0, "eth": 3000.0, "btc": 80010.0, "sol": 150.5, "usd": 9.0})
    by = {r["code"]: r for r in rates}
    assert by["eth"]["usdPrice"] == 3000.0 and "tomanPrice" not in by["eth"]
    assert by["btc"]["price"] == 80000.0 and by["btc"]["usdPrice"] == 80010.0 and by["btc"]["tomanPrice"] == 8001000000.0
    assert by["sol"]["tomanPrice"] == 15050000.0
    assert "usdPrice" not in by["ada"] and "usdPrice" not in by["usd"]


def test_annotate_without_the_usdt_row_adds_no_toman_price():
    rates = [{"code": "sol", "kind": "crypto", "quote": "usd", "price": 150.0}]
    ut.annotate(rates, {"sol": 150.0})
    assert rates[0]["usdPrice"] == 150.0 and "tomanPrice" not in rates[0]


def test_new_fiat_codes_compute_through_the_converter_table_with_readable_units():
    import importlib.util
    spec = importlib.util.spec_from_file_location("snap_ut", pathlib.Path(ut.__file__).parent / "gheymat_snapshot.py")
    snap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(snap)
    table = {"EUR": 1.0, "GEL": 2.77, "UZS": 13085.0, "TJS": 9.9, "KZT": 499.0, "PHP": 68.5, "VND": 27900.0,
             "PKR": 295.0, "BDT": 133.5, "RON": 5.35, "BGN": 1.94, "ISK": 136.0, "BRL": 6.2, "ARS": 1740.0}
    rows = {r["code"]: r for r in snap.compute_cross_rates(table, 297000, 297500, INSTRUMENTS)}
    assert set(NEW_FIAT) <= set(rows)
    assert all(rows[c]["computed"] and rows[c]["buy"] >= 100 for c in NEW_FIAT)
    assert rows["uzs"]["unit"] == 100 and rows["uzs"]["sell"] == round(100 * 297500 / 13085.0)
    assert snap.compute_cross_rates({"EUR": 1.0}, 297000, 297500, INSTRUMENTS) == []


def test_one_unknown_pair_drops_only_its_own_row():
    class Picky:
        def get(self, url, params=None, timeout=None):
            pairs = params["pair"].split(",")
            if len(pairs) > 1 or pairs[0] == "SUIUSD":
                return Resp({"error": ["EQuery:Unknown asset pair"]})
            code = next(c for c, (p, _) in ut.PAIRS.items() if p == pairs[0])
            return Resp(payload({code: 2.0}))

    prices = ut.primary_prices(Picky(), time.monotonic() + 5)
    assert "sui" not in prices and prices["sol"] == 2.0 and len(prices) == len(ut.PAIRS) - 1


def test_transport_failure_makes_no_per_pair_calls():
    calls = []

    class Down:
        def get(self, url, params=None, timeout=None):
            calls.append(params["pair"])
            raise requests.ConnectionError("down")

    assert ut.primary_prices(Down(), time.monotonic() + 5) == {}
    assert len(calls) == 1


def test_per_pair_calls_stop_at_the_deadline(monkeypatch):
    clock = iter([0.0, 1.0, 6.0, 6.0, 6.0])
    monkeypatch.setattr(ut.time, "monotonic", lambda: next(clock, 6.0))
    calls = []

    class Picky:
        def get(self, url, params=None, timeout=None):
            calls.append(params["pair"])
            return Resp({"error": ["EQuery:Unknown asset pair"]})

    assert ut.primary_prices(Picky(), 5.0) == {}
    assert len(calls) == 2


def test_parse_skips_malformed_entries():
    payload = {"data": {"ticker": [{"symbol": "BTC-USDT"}, {"last": "1"}, "x", {"symbol": "ETH-USDT", "last": "2"}]}}
    assert ut.parse_second(payload) == {"eth": 2.0}
    assert ut.parse_third([{"currency_pair": "BTC_USDT"}, {"currency_pair": "ETH_USDT", "last": "3"}]) == {"eth": 3.0}
