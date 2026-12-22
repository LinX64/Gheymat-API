import base64
import json
import math
import pathlib
import sys

import pytest

from test_live_first import INSTRUMENTS, clean_env, iso, mod, run_main
from test_assemble_site import CODE, KEY_ENV, MASTER, PUBLIC, SEALER, SIGNING
from test_gheymat_forecast import NOW, TODAY, walk

import accuracy_report
import assemble_site as asm
import crypto_markets
import forecast_report
import gheymat_ai
import gheymat_forecast as fc
import gheymat_seal as gs
import source_libs
import usd_ticker
import verify_sealed as vs

UNUSABLE = ["nan", "inf", "-inf", "-5", -5, float("nan"), float("inf"), 10 ** 400]
BAD = UNUSABLE + ["0", 0]


def codes_of(snapshot):
    return {r["code"] for r in snapshot["rates"]}


@pytest.mark.parametrize("bad", UNUSABLE)
def test_live_parser_drops_only_the_bad_row(bad):
    raw = {"usd1": bad, "usd2": "5", "eur1": "7", "eur2": bad, "gbp1": "9", "gbp2": "8",
           "emami1": bad, "gol18": bad, "mithqal": "3"}
    assert codes_of(mod.build_snapshot(raw, INSTRUMENTS)) == {"gbp", "mithqal"}


@pytest.mark.parametrize("zero", ["0", 0])
def test_live_parser_drops_a_row_with_no_usable_value(zero):
    raw = {"usd1": zero, "usd2": zero, "emami1": zero, "gol18": zero, "mithqal": "3"}
    assert codes_of(mod.build_snapshot(raw, INSTRUMENTS)) == {"mithqal"}


def test_live_parser_keeps_a_row_with_an_absent_side():
    assert codes_of(mod.build_snapshot({"usd1": "5", "eur2": ""  , "eur1": "7"}, INSTRUMENTS)) == {"usd", "eur"}


@pytest.mark.parametrize("bad", BAD)
def test_primary_parser_drops_only_the_bad_row(bad):
    rows = [{"ab": "jpy", "ps": [{"ts": iso(1), "bp": bad, "sp": bad}]},
            {"ab": "gram", "ps": [{"ts": iso(1), "sp": bad}]},
            {"ab": "eur", "ps": [{"ts": iso(1), "bp": 5, "sp": 6}]}]
    assert codes_of(mod.build_hansha_snapshot(rows, INSTRUMENTS)) == {"eur"}


@pytest.mark.parametrize("bad", UNUSABLE)
def test_library_parser_drops_only_the_bad_row(bad):
    class Asset:
        def __init__(self, code, sell):
            self.code, self.sell, self.buy, self.price = code, sell, 5, sell

    class Prices(list):
        updated_at = None

    prices = Prices([Asset("usd", bad), Asset("eur", 7), Asset("gol18", bad)])
    assert codes_of(source_libs.snapshot_from_prices(prices, INSTRUMENTS, iso(1), 1)) == {"eur"}


def test_primary_parser_survives_a_unit_overflow():
    rows = [{"ab": "jpy", "ps": [{"ts": iso(1), "bp": 1e308, "sp": 1e308}]}]
    assert codes_of(mod.build_hansha_snapshot(rows, INSTRUMENTS)) == set()


def test_ticker_ignores_huge_numbers():
    assert usd_ticker.positive(10 ** 400) is None
    assert usd_ticker.parse({"result": {"XXBTZUSD": {"c": [10 ** 400]}}}) == {}
    assert "btc" not in usd_ticker.merge({"usdt": 1e200}, {"btc": 1e200}, {})


def test_market_stats_drop_a_coin_with_a_non_finite_change():
    item = {"symbol": "BTC-USDT", "high": 2, "low": 1, "volValue": 3, "last": 1.5, "changeRate": "nan"}
    assert crypto_markets.parse_second({"data": {"ticker": [item]}}) == {}


def test_sealing_refuses_non_finite_numbers():
    with pytest.raises(ValueError):
        SEALER.seal("v1/latest", {"a": float("nan")})


def test_loaded_carried_data_is_cleaned(tmp_path):
    doc = {"points": [{"ts": "a", "price": float("nan")}, {"ts": "b", "price": 2.0, "buy": None}],
           "codes": {"usd": {"d": [float("inf"), 4]}}}
    (tmp_path / "doc").write_text(json.dumps(doc), encoding="utf-8")
    assert gs.load_published(tmp_path, "doc", None) == {
        "points": [{"ts": "b", "price": 2.0, "buy": None}], "codes": {"usd": {"d": [None, 4]}}}


def sealing(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "SEALER", SEALER)
    monkeypatch.setattr(mod, "PLAIN_ALSO", False)
    monkeypatch.setattr(mod, "_DIST_ROOT", tmp_path)


def test_bad_optional_document_is_skipped_and_the_old_one_stays(monkeypatch, tmp_path):
    sealing(monkeypatch, tmp_path)
    mod.write(tmp_path / "v1" / "crypto" / "markets", {"a": 1})
    mod.write(tmp_path / "v1" / "crypto" / "markets", {"a": float("nan")})
    assert gs.load_published(tmp_path, "v1/crypto/markets", SEALER) == {"a": 1}
    with pytest.raises(ValueError):
        mod.write(tmp_path / "v1" / "latest", {"a": float("nan")})


def test_publish_survives_a_non_finite_optional_document(monkeypatch, tmp_path):
    snap = mod.build_snapshot({"usd1": "5", "usd2": "4", "eur1": "7", "eur2": "6", "last_modified": float("nan")}, INSTRUMENTS)
    run_main(monkeypatch, tmp_path, lambda order: [snap])
    monkeypatch.setattr(mod.usd_ticker, "fetch", lambda s, stats: {})
    monkeypatch.setattr(mod.crypto_markets, "build", lambda *a: (_ for _ in ()).throw(OverflowError()))
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", KEY_ENV["GHEYMAT_PAYLOAD_KEY"])
    monkeypatch.setenv("GHEYMAT_SIGNING_KEY", KEY_ENV["GHEYMAT_SIGNING_KEY"])
    assert mod.main() == 0
    latest = gs.load_published(tmp_path / "out", "v1/latest", SEALER)
    assert latest["sourceModified"] is None and [r["code"] for r in latest["rates"]] == ["usd", "eur"]


def sealed_with_nan(folder, logical, obj):
    nonce = b"n" * gs.NONCE_LEN
    aad = gs.header(logical, 1_000_000, nonce)
    cipher = gs.ChaCha20Poly1305(SEALER.enc_key).encrypt(nonce, json.dumps(obj).encode(), aad)
    envelope = {"v": 2, "kid": 1, "issued": 1_000_000, "nonce": gs.b64(nonce), "ciphertext": gs.b64(cipher),
                "sig": gs.b64(SIGNING.sign(aad + cipher))}
    path = folder / SEALER.opaque_path(logical)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(envelope), encoding="utf-8")


def test_site_assembly_survives_an_old_document_with_non_finite_numbers(tmp_path):
    src = tmp_path / "dist"
    sealed_with_nan(src, "v1/latest", {"rates": []})
    sealed_with_nan(src, f"v1/ai/forecast/{CODE}", {"likely": float("nan")})
    asm.assemble(src, tmp_path / "site", SEALER)
    assert asm.read_sealed(tmp_path / "site" / "v2", f"v2/ai/forecast/{CODE}", SEALER)[0] == {"likely": None}


def test_verify_refuses_a_non_finite_latest(tmp_path):
    codes = sorted(vs.load_instrument_codes()[0])
    doc = {"source": "hansha", "fetchedAt": "x", "rates": [{"code": c, "sell": float("nan")} for c in codes]}
    sealed_with_nan(tmp_path, "v1/latest", doc)
    with pytest.raises(ValueError):
        vs.verify(tmp_path, MASTER, PUBLIC, None, 10 ** 12)


def test_history_step_failure_does_not_stop_the_publish(monkeypatch, tmp_path):
    snap = mod.build_snapshot({"usd1": "5", "usd2": "4", "eur1": "7", "eur2": "6"}, INSTRUMENTS)
    run_main(monkeypatch, tmp_path, lambda order: [snap], args=("--history",))
    monkeypatch.setattr(mod.usd_ticker, "fetch", lambda s, stats: {})

    def boom(*a, **k):
        raise OverflowError()
    monkeypatch.setattr(mod.crypto_history, "run", boom)
    assert mod.main() == 0
    assert (tmp_path / "out" / "v1" / "latest").exists() and (tmp_path / "out" / "health").exists()


def test_toman_price_overflow_is_left_out():
    rates = [{"code": "usdt", "quote": "toman", "kind": "crypto", "price": 1e200},
             {"code": "btc", "quote": "usd", "kind": "crypto", "price": 1.0}]
    usd_ticker.annotate(rates, {"btc": 1e200})
    assert rates[1]["usdPrice"] == 1e200 and "tomanPrice" not in rates[1]


def test_history_files_skip_a_day_without_values(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "SEALER", None)
    mod.write_history_files(tmp_path, {"codes": {"usd": {"2026-01-01": [None, None], "2026-01-02": [1, 2]}}})
    doc = json.loads((tmp_path / "v1" / "history" / "usd").read_text(encoding="utf-8"))
    assert [p["date"] for p in doc["points"]] == ["2026-01-02"]


BAD_CLOSES = [-1, 0, float("nan"), float("inf"), float("-inf"), True, "x", None]


def closes_with(bad):
    return {"2026-01-01": [5, 6], "2026-01-02": [None, None] if bad is None else [5, bad], "2026-01-03": [5, 7.5]}


def history_points(tmp_path, monkeypatch, series):
    monkeypatch.setattr(mod, "SEALER", None)
    mod.write_history_files(tmp_path, {"codes": {"usd": series}})
    return json.loads((tmp_path / "v1" / "history" / "usd").read_text(encoding="utf-8"))["points"]


@pytest.mark.parametrize("bad", BAD_CLOSES)
def test_history_files_drop_an_invalid_close(tmp_path, monkeypatch, bad):
    points = history_points(tmp_path, monkeypatch, closes_with(bad))
    assert [(p["date"], p["price"]) for p in points] == [("2026-01-01", 6.0), ("2026-01-03", 7.5)]


PARSERS = [gheymat_ai.points_from_series, forecast_report.points_from_daily]


@pytest.mark.parametrize("parse", PARSERS)
@pytest.mark.parametrize("bad", BAD_CLOSES)
def test_series_parsers_drop_an_invalid_close(parse, bad):
    assert parse(closes_with(bad)) == [{"date": "2026-01-01", "price": 6.0}, {"date": "2026-01-03", "price": 7.5}]


@pytest.mark.parametrize("parse", PARSERS)
def test_series_parsers_keep_a_buy_without_a_sell(parse):
    assert parse({"2026-01-01": [5, None]}) == [{"date": "2026-01-01", "price": 5.0}]


@pytest.mark.parametrize("bad", BAD_CLOSES)
def test_report_close_rejects_an_invalid_value(bad):
    assert accuracy_report._close(closes_with(bad)["2026-01-02"]) is None
    assert accuracy_report.quality(closes_with(bad))["badCloses"] == 1


def test_report_close_keeps_int_and_float():
    assert accuracy_report._close([5, 6]) == 6 and accuracy_report._close([5, 7.5]) == 7.5
    assert accuracy_report._close([5, None]) == 5


def test_history_ends_on_the_forecast_basis_after_an_invalid_latest_close(tmp_path, monkeypatch):
    series = {p["date"]: [None, p["price"]] for p in walk()}
    series[max(series)] = [None, -1]
    last = history_points(tmp_path, monkeypatch, series)[-1]
    doc, reason = fc.build_forecast("usd", gheymat_ai.points_from_series(series), TODAY, NOW)
    assert reason is None
    assert doc["basis"] == {"date": last["date"], "price": last["price"]}
