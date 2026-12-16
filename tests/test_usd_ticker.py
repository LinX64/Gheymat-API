import json
import pathlib
import sys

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


def test_every_usd_crypto_row_without_bonbast_key_has_a_pair():
    rows = {i["code"] for i in INSTRUMENTS if i["kind"] == "crypto" and i["quote"] == "usd" and i["bonbast_key"] is None}
    assert rows == set(ut.PAIRS)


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


def test_fetch_is_one_bounded_call_and_failures_log_one_neutral_line(capsys):
    sess = Sess(Resp(payload({"sol": 150})))
    assert ut.fetch(sess) == {"sol": 150.0}
    params, timeout = sess.args
    assert timeout <= 5 and params["pair"].count(",") == len(ut.PAIRS) - 1
    assert capsys.readouterr().err == ""
    for resp in (Resp({}, bad=True), Resp(ValueError), Resp({"error": [], "result": {}})):
        assert ut.fetch(Sess(resp)) == {}
    assert capsys.readouterr().err == "usd-ticker: unavailable\n" * 3


def test_failed_transport_returns_empty():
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

    prices = ut.fetch(Picky())
    assert "sui" not in prices and prices["sol"] == 2.0 and len(prices) == len(ut.PAIRS) - 1


def test_transport_failure_makes_no_per_pair_calls():
    calls = []

    class Down:
        def get(self, url, params=None, timeout=None):
            calls.append(params["pair"])
            raise requests.ConnectionError("down")

    assert ut.fetch(Down()) == {}
    assert len(calls) == 1


def test_per_pair_calls_stop_at_the_deadline(monkeypatch):
    clock = iter([0.0, 1.0, 6.0, 6.0, 6.0])
    monkeypatch.setattr(ut.time, "monotonic", lambda: next(clock, 6.0))
    calls = []

    class Picky:
        def get(self, url, params=None, timeout=None):
            calls.append(params["pair"])
            return Resp({"error": ["EQuery:Unknown asset pair"]})

    assert ut.fetch(Picky()) == {}
    assert len(calls) == 2
