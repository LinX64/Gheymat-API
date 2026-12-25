import importlib.util
import pathlib
from datetime import UTC, datetime

import pytest
import requests

import feed_guard
import feed_history
import feed_publish
import feed_sources

SPEC = importlib.util.spec_from_file_location(
    "gheymat_snapshot", pathlib.Path(__file__).resolve().parents[1] / "tools" / "gheymat_snapshot.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


@pytest.fixture(autouse=True)
def no_repairs(monkeypatch, tmp_path):
    monkeypatch.setattr(feed_history, "INTRADAY_REPAIRS", tmp_path / "no-repairs.json")


RAW = {
    "usd1": "265200", "usd2": "265000", "eur1": "294800", "eur2": "294600", "jpy1": "17750", "jpy2": "17700",
    "emami1": "268000000", "emami12": "265000000", "azadi1": "258000000", "azadi12": "253000000",
    "gol18": "26136940", "mithqal": "113220000", "ounce": "4094.2", "bitcoin": "81476.39",
    "last_modified": "October 14, 2026 19:06", "created": "x", "hour": "22", "minute": "36",
}


def test_build_snapshot_maps_currency_coin_gold_and_crypto():
    snap = feed_sources.build_snapshot(RAW, mod.load_instruments())
    by = {r["code"]: r for r in snap["rates"]}
    assert by["usd"]["buy"] == 265000 and by["usd"]["sell"] == 265200
    assert by["jpy"]["unit"] == 10
    assert by["emami"]["buy"] == 265000000 and by["emami"]["sell"] == 268000000
    assert by["gram"]["price"] == 26136940 and by["gram"]["buy"] is None
    assert by["ounce"]["quote"] == "usd" and by["btc"]["price"] == 81476.39
    assert snap["sourceModified"] == "October 14, 2026 19:06"
    assert "gbp" not in by
    assert all(r["computed"] is False for r in snap["rates"])
    assert all(r["buyRaw"] is None and r["sellRaw"] is None for r in snap["rates"])


def test_refuses_thin_payload():
    snap = feed_sources.build_snapshot({"usd1": "1", "usd2": "1"}, mod.load_instruments())
    assert len(snap["rates"]) < 29


def test_build_snapshot_never_produces_computed_rows():
    instruments = mod.load_instruments()
    computed_codes = {i["code"] for i in instruments if i.get("computed")}
    assert computed_codes == {"pln", "nzd", "krw", "mxn", "zar", "idr", "czk", "huf", "gel", "uzs", "tjs", "kzt", "php", "vnd", "pkr",
                              "bdt", "ron", "bgn", "isk", "brl", "ars", "kgs", "tmt", "syp"}
    snap = feed_sources.build_snapshot(RAW, instruments)
    assert {r["code"] for r in snap["rates"]}.isdisjoint(computed_codes)


def test_floor_check_count_is_unaffected_by_computed_instruments_being_in_the_table():
    instruments = mod.load_instruments()
    direct_only = [i for i in instruments if not i.get("computed")]
    with_computed = feed_sources.build_snapshot(RAW, instruments)["rates"]
    direct_count = feed_sources.build_snapshot(RAW, direct_only)["rates"]
    assert len(with_computed) == len(direct_count)


def test_parse_converter_table_coerces_and_rejects_non_dict():
    assert feed_sources.parse_converter_table({"EUR": 1, "PLN": "4.36856", "bad": "x", "USD": None}) == {
        "EUR": 1.0, "PLN": 4.36856}
    assert feed_sources.parse_converter_table([1, 2, 3]) is None
    assert feed_sources.parse_converter_table("nope") is None
    assert feed_sources.parse_converter_table(None) is None


class _FakeResponse:
    text = ""
    headers: dict = {}

    def __init__(self, status=200, body=None, json_error=False):
        self.status_code = status
        self._body = body
        self._json_error = json_error

    def raise_for_status(self):
        if self.status_code != 200:
            raise requests.HTTPError(f"{self.status_code}")

    def json(self):
        if self._json_error:
            raise ValueError("bad json")
        return self._body


class _FakeSession:
    def __init__(self, response):
        self._response = response
        self.posts = []

    def post(self, url, headers=None, timeout=None):
        self.posts.append((url, headers, timeout))
        return self._response


def test_fetch_converter_sends_xhr_headers_with_no_token_and_no_content_type():
    session = _FakeSession(_FakeResponse(200, {"EUR": 1, "PLN": 4.36856}))
    table = feed_sources.fetch_converter(session)
    assert table == {"EUR": 1.0, "PLN": 4.36856}
    url, headers, timeout = session.posts[0]
    assert url == f"{feed_sources.BASE}/converter" and timeout == 20
    assert headers["x-requested-with"] == "XMLHttpRequest"
    assert "content-type" not in headers
    assert len(session.posts) == 1 and len(session.posts[0]) == 3


def test_fetch_converter_returns_none_and_logs_on_http_error_non_json_or_non_dict_body(capsys):
    assert feed_sources.fetch_converter(_FakeSession(_FakeResponse(403))) is None
    assert feed_sources.fetch_converter(_FakeSession(_FakeResponse(200, json_error=True))) is None
    assert feed_sources.fetch_converter(_FakeSession(_FakeResponse(200, [1, 2, 3]))) is None
    err = capsys.readouterr().err
    assert err.count("converter:") == 3


COMPUTED_INSTRUMENTS = [i for i in mod.load_instruments() if i.get("computed")]


def test_compute_cross_rates_formula_and_per_key_skip():
    table = {"EUR": 1.0, "PLN": 4.36856, "HUF": 0.0, "ZAR": -1.0}
    rates = feed_sources.compute_cross_rates(table, 294600, 294800, COMPUTED_INSTRUMENTS)
    by = {r["code"]: r for r in rates}
    assert set(by) == {"pln"}
    assert by["pln"]["computed"] is True and by["pln"]["price"] is None
    assert by["pln"]["buy"] == round(1 * 294600 * (1.0 / 4.36856))
    assert by["pln"]["sell"] == round(1 * 294800 * (1.0 / 4.36856))


class _PoundSession:
    def __init__(self, rate, day="2026-12-23"):
        self.rate, self.day, self.calls = rate, day, 0

    def get(self, url, timeout=None):
        self.calls += 1
        if self.rate is None:
            raise mod.requests.ConnectionError
        return _PoundReply([{"date": self.day, "base": "EUR", "quote": "SYP", "rate": self.rate}])


class _PoundReply:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


POUND_NOW = datetime(2026, 12, 23, 12, tzinfo=UTC).timestamp()


def test_pound_rate_is_refreshed_once_in_six_hours_and_survives_a_failure(tmp_path):
    session = _PoundSession(130.54)
    mod.refresh_pound_rate(session, tmp_path, POUND_NOW)
    mod.refresh_pound_rate(session, tmp_path, POUND_NOW + 3600)
    assert session.calls == 1
    mod.refresh_pound_rate(_PoundSession(None), tmp_path, POUND_NOW + 25000)
    assert feed_sources.pound_rate(tmp_path, POUND_NOW + 25000) == 130.54


def test_reading_the_pound_rate_never_asks_the_network(tmp_path, monkeypatch):
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(mod.time, "time", lambda: POUND_NOW)
    instruments = [i for i in mod.load_instruments() if i["code"] in ("syp", "kgs")]
    direct = [{"code": "eur", "buy": 294600, "sell": 294800}]
    rows = feed_sources.fetch_computed_rates(None, direct, instruments, lambda s: {"EUR": 1.0, "KGS": 93.3})
    assert [r["code"] for r in rows] == ["kgs"]


def test_a_stale_or_out_of_range_pound_file_is_ignored(tmp_path):
    mod.refresh_pound_rate(_PoundSession(13872.5), tmp_path, POUND_NOW)
    assert feed_sources.pound_rate(tmp_path, POUND_NOW) is None
    mod.refresh_pound_rate(_PoundSession(130.54), tmp_path, POUND_NOW + 25000)
    assert feed_sources.pound_rate(tmp_path, POUND_NOW + 25000) == 130.54
    assert feed_sources.pound_rate(tmp_path, POUND_NOW + 9 * 86400) is None
    assert feed_sources.pound_rate(None, POUND_NOW) is None


def test_the_pound_attempt_is_saved_before_the_request(tmp_path):
    seen = []

    class Checking(_PoundSession):
        def get(self, url, timeout=None):
            seen.append(feed_guard.json.loads((tmp_path / feed_sources.POUND_FILE).read_text(encoding="utf-8"))["tried"])
            return super().get(url, timeout)

    mod.refresh_pound_rate(Checking(130.54), tmp_path, POUND_NOW)
    assert seen == [POUND_NOW]


def test_an_unwritable_state_folder_never_raises(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    session = _PoundSession(130.54)
    mod.refresh_pound_rate(session, blocked, POUND_NOW)
    assert session.calls == 0
    assert feed_sources.pound_rate(blocked, POUND_NOW) is None


def test_the_pound_row_never_uses_the_converter_value(monkeypatch):
    monkeypatch.setattr(feed_sources, "pound_rate", lambda *args: None)
    instruments = [i for i in mod.load_instruments() if i["code"] in ("syp", "kgs")]
    direct = [{"code": "eur", "buy": 294600, "sell": 294800}]
    table = {"EUR": 1.0, "SYP": 13872.5, "KGS": 93.3}
    assert [r["code"] for r in feed_sources.fetch_computed_rates(None, direct, instruments, lambda s: dict(table))] == ["kgs"]
    monkeypatch.setattr(feed_sources, "pound_rate", lambda *args: 130.54)
    rows = {r["code"]: r for r in feed_sources.fetch_computed_rates(None, direct, instruments, lambda s: dict(table))}
    assert (rows["syp"]["buy"], rows["syp"]["sell"]) == (2257, 2258)


def test_compute_cross_rates_carries_unrounded_buy_raw_sell_raw():
    table = {"EUR": 1.0, "PLN": 4.36856}
    rates = feed_sources.compute_cross_rates(table, 294600, 294800, COMPUTED_INSTRUMENTS)
    pln = next(r for r in rates if r["code"] == "pln")
    k = 1.0 / 4.36856
    assert pln["buyRaw"] == pytest.approx(294600 * k)
    assert pln["sellRaw"] == pytest.approx(294800 * k)
    assert round(pln["buyRaw"]) == pln["buy"]
    assert round(pln["sellRaw"]) == pln["sell"]
    assert pln["buyRaw"] != pln["buy"]


def test_compute_cross_rates_skips_non_finite_rate_without_crashing():
    table = {"EUR": 1.0, "PLN": float("nan"), "HUF": float("inf")}
    rates = feed_sources.compute_cross_rates(table, 294600, 294800, COMPUTED_INSTRUMENTS)
    assert rates == []


def test_compute_cross_rates_drops_everything_without_a_eur_quote_or_a_good_pivot():
    table = {"EUR": 1.0, "PLN": 4.36856}
    assert feed_sources.compute_cross_rates(table, None, 294800, COMPUTED_INSTRUMENTS) == []
    assert feed_sources.compute_cross_rates(table, 294600, None, COMPUTED_INSTRUMENTS) == []
    rebased = {"EUR": 0.9, "PLN": 4.36856}
    assert feed_sources.compute_cross_rates(rebased, 294600, 294800, COMPUTED_INSTRUMENTS) == []


def test_fetch_computed_rates_skips_the_network_call_when_eur_quote_is_unusable():
    instruments = mod.load_instruments()
    calls = []

    def fake(session):
        calls.append(1)
        return {"EUR": 1.0, "PLN": 4.36856}

    no_eur = [{"code": "usd", "buy": 1, "sell": 2}]
    assert feed_sources.fetch_computed_rates(None, no_eur, instruments, fetcher=fake) == [] and calls == []
    thin_eur = [{"code": "eur", "buy": None, "sell": None}]
    assert feed_sources.fetch_computed_rates(None, thin_eur, instruments, fetcher=fake) == [] and calls == []


def test_fetch_computed_rates_end_to_end_with_an_injected_table():
    instruments = mod.load_instruments()
    direct = [{"code": "eur", "buy": 294600, "sell": 294800}]
    table = {"EUR": 1.0, "PLN": 4.36856}
    rates = feed_sources.fetch_computed_rates(None, direct, instruments, fetcher=lambda session: table)
    assert [r["code"] for r in rates] == ["pln"]
    assert feed_sources.fetch_computed_rates(None, direct, instruments, fetcher=lambda session: None) == []


def test_merge_rates_reorders_to_instrument_table_order_and_is_a_noop_when_empty():
    instruments = mod.load_instruments()
    direct = [{"code": "usd"}, {"code": "qar"}, {"code": "btc"}]
    computed = [{"code": "huf"}, {"code": "pln"}]
    merged = feed_sources.merge_rates(direct, computed, instruments)
    assert [r["code"] for r in merged] == ["usd", "qar", "pln", "huf", "btc"]
    assert feed_sources.merge_rates(direct, [], instruments) is direct


def test_intraday_skips_computed_rows(tmp_path):
    snap = {"fetchedAt": "2026-10-15T09:00:00Z", "rates": [
        {"code": "usd", "buy": 1, "sell": 2, "price": None, "computed": False},
        {"code": "pln", "buy": 3, "sell": 4, "price": None, "computed": True},
    ]}
    assert mod.append_intraday(tmp_path, snap) == 1
    assert (tmp_path / "v1" / "intraday" / "usd").exists()
    assert not (tmp_path / "v1" / "intraday" / "pln").exists()


def test_intraday_appends_and_trims(tmp_path):
    snap = feed_sources.build_snapshot(RAW, mod.load_instruments())
    now = mod.datetime.now(mod.UTC)
    stamp = lambda d: (now - d).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = stamp(feed_history.timedelta(hours=1))
    old = {"code": "usd", "days": 7, "points": [
        {"ts": stamp(feed_history.timedelta(days=30)), "buy": 1, "sell": 2, "price": None},
        {"ts": recent, "buy": 264000, "sell": 264200, "price": None},
    ]}
    (tmp_path / "v1" / "intraday").mkdir(parents=True)
    (tmp_path / "v1" / "intraday" / "usd").write_text(__import__("json").dumps(old), encoding="utf-8")
    assert mod.append_intraday(tmp_path, snap) == len(snap["rates"])
    usd = __import__("json").loads((tmp_path / "v1" / "intraday" / "usd").read_text(encoding="utf-8"))
    assert [p["ts"] for p in usd["points"]][0] == recent
    assert usd["points"][-1]["sell"] == 265200
    assert mod.append_intraday(tmp_path, snap) == 0


FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "archive-2020-03-20.html"


def test_parse_archive_fixture():
    shown, values = feed_sources.parse_archive(FIXTURE.read_text(encoding="utf-8"))
    assert shown == "2020-03-20"
    assert values["usd"] == (16000, 16100)
    assert values["emami"] == (6000000, 6200000)
    assert "half" in values and "quarter" in values and "gerami" in values
    assert len(values) >= 30


def test_fill_days_stops_on_identical_payload_run():
    daily = {"start": "2012-10-09", "codes": {}}
    same = {"usd": (1, 2), **{f"c{i}": (i, i + 1) for i in range(25)}}
    dates = [f"2020-01-{d:02d}" for d in range(10, 0, -1)]
    calls = []

    def fake(date):
        calls.append(date)
        return date, same

    got = feed_history.fill_days(None, daily, dates, pace=0, fetcher=fake)
    assert got == 0 and len(calls) == feed_history.BLOCK_RUN + 1
    assert daily["codes"] == {}


def test_backfill_dates_walk_back_from_earliest_known():
    daily = {"start": "2012-10-09", "codes": {"usd": {"2020-03-20": [1, 2], "2020-03-19": [1, 2]}}}
    assert feed_history.backfill_dates(daily, 3) == ["2020-03-18", "2020-03-17", "2020-03-16"]
    daily["start"] = "2020-03-18"
    assert feed_history.backfill_dates(daily, 5) == ["2020-03-18"]


def test_history_files_from_daily(tmp_path):
    daily = {"start": "2012-10-09", "codes": {"usd": {"2020-03-20": [16000, 16100], "2020-03-19": [15900, 16000]}}}
    assert feed_history.write_history_files(tmp_path, daily) == 1
    h = __import__("json").loads((tmp_path / "v1" / "history" / "usd").read_text(encoding="utf-8"))
    assert [p["date"] for p in h["points"]] == ["2020-03-19", "2020-03-20"] and h["points"][-1]["price"] == 16100.0


def test_seal_roundtrip_and_tamper():
    import base64, os, pytest
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import sys as _sys
    _sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
    import gheymat_seal as gs
    priv = Ed25519PrivateKey.generate()
    sealer = gs.Sealer(os.urandom(32), priv)
    env = sealer.seal("v1/latest", {"seq": 1, "rates": []}, issued=1000)
    assert env["v"] == 2 and env["kid"] == 1 and "path" not in env
    assert gs.open_envelope(env, sealer.payload_key, priv.public_key(), "v1/latest", max_age=None) == {"seq": 1, "rates": []}
    with pytest.raises(gs.EnvelopeError):
        gs.open_envelope(env, sealer.payload_key, priv.public_key(), "v1/instruments", max_age=None)
    sealed = base64.b64decode(env["ciphertext"])
    bad = dict(env, ciphertext=base64.b64encode(bytes([sealed[0] ^ 1]) + sealed[1:]).decode())
    with pytest.raises(gs.EnvelopeError):
        gs.open_envelope(bad, sealer.payload_key, priv.public_key(), "v1/latest", max_age=None)
    with pytest.raises(gs.EnvelopeError):
        gs.open_envelope(env, sealer.payload_key, priv.public_key(), "v1/latest", max_age=10)
    p = sealer.opaque_path("v1/latest")
    assert p.startswith("d/") and len(p) == 34 and p == sealer.opaque_path("v1/latest") and p != sealer.opaque_path("v1/health")


def test_write_seals_at_the_opaque_path_and_the_state_reads_back(tmp_path):
    import os
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import gheymat_seal as gs
    sealer = gs.Sealer(os.urandom(32), Ed25519PrivateKey.generate())
    feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = tmp_path, sealer, False
    try:
        daily = {"start": "2012-10-09", "codes": {"usd": {"2020-03-20": [16000, 16100]}}}
        feed_history.save_daily(tmp_path, daily)
        assert not (tmp_path / "v1" / "daily.json").exists()
        assert (tmp_path / sealer.opaque_path("v1/daily.json")).exists()
        assert gs.load_published(tmp_path, "v1/daily.json", sealer) == daily
        assert mod.load_daily(tmp_path) == daily
        snap = feed_sources.build_snapshot(RAW, mod.load_instruments())
        assert mod.append_intraday(tmp_path, snap) == len(snap["rates"])
        assert not (tmp_path / "v1" / "intraday" / "usd").exists()
        assert mod.append_intraday(tmp_path, snap) == 0
        later_ts = (mod.datetime.strptime(snap["fetchedAt"], "%Y-%m-%dT%H:%M:%SZ")
                    + feed_history.timedelta(minutes=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        later = dict(snap, fetchedAt=later_ts)
        assert mod.append_intraday(tmp_path, later) == len(snap["rates"])
        usd = gs.load_published(tmp_path, "v1/intraday/usd", sealer)
        assert [p["ts"] for p in usd["points"]] == [snap["fetchedAt"], later_ts]
        feed_publish.SEALER = gs.Sealer(os.urandom(32), Ed25519PrivateKey.generate())
        assert mod.load_daily(tmp_path) == {"start": feed_history.ARCHIVE_START, "codes": {}}
    finally:
        feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = None, None, True


def test_stale_plain_state_is_removed_once_plain_files_are_off(tmp_path):
    import json, os
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import gheymat_seal as gs
    sealer = gs.Sealer(os.urandom(32), Ed25519PrivateKey.generate())
    stale = {"start": "2012-10-09", "codes": {"usd": {"2020-03-20": [1, 2]}}}
    fresh = {"start": "2012-10-09", "codes": {"usd": {"2020-03-20": [1, 2], "2020-03-21": [3, 4]}}}
    plain = tmp_path / "v1" / "daily.json"
    plain.parent.mkdir(parents=True)
    plain.write_text(json.dumps(stale), encoding="utf-8")
    feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = tmp_path, sealer, False
    try:
        assert mod.load_daily(tmp_path) == stale
        feed_history.save_daily(tmp_path, fresh)
        assert not plain.exists()
        assert mod.load_daily(tmp_path) == fresh
        feed_history.save_daily(tmp_path, stale)
        assert mod.load_daily(tmp_path) == stale and not plain.exists()
    finally:
        feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = None, None, True


def test_archive_guard_refuses_a_shrunken_state(tmp_path):
    import os
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import gheymat_seal as gs
    sealer = gs.Sealer(os.urandom(32), Ed25519PrivateKey.generate())
    feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = tmp_path, sealer, False
    try:
        small = {"start": "2012-10-09", "codes": {"usd": {f"2020-01-{d:02d}": [1, 2] for d in range(1, 10)}}}
        assert mod.archive_shrank(tmp_path, small) is None
        mod.write(tmp_path / "health", {"ok": True, "archiveDays": 999})
        assert mod.archive_shrank(tmp_path, small) is None
        mod.write(tmp_path / "health", {"ok": True, "archiveDays": 4000})
        assert mod.archive_shrank(tmp_path, small) == (4000, 9)
        assert mod.archive_shrank(tmp_path, {"start": "2012-10-09", "codes": {}}) == (4000, 0)
        big = {"start": "2012-10-09", "codes": {"usd": {f"d{i}": [1, 2] for i in range(2000)}}}
        assert mod.archive_shrank(tmp_path, big) is None
        mod.write(tmp_path / "health", {"ok": True, "archiveDays": "4000"})
        assert mod.archive_shrank(tmp_path, small) is None
    finally:
        feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = None, None, True


def test_hansha_mark_is_the_newest_first_point():
    rows = [
        {"ab": "usd", "ps": [{"ts": "2026-11-07T20:01:45Z"}, {"ts": "2026-11-07T21:00:00Z"}]},
        {"ab": "eur", "ps": [{"ts": "2026-11-07T20:03:10Z"}]},
        {"ab": "gbp", "ps": []},
        {"ab": "aed"},
        {"ab": "try", "ps": [{"ts": "not a time"}]},
        "junk",
    ]
    assert mod.hansha_mark(rows) == "2026-11-07T20:03:10Z"
    assert mod.hansha_mark([]) is None


def test_write_is_atomic_and_leaves_no_temp_file(tmp_path, monkeypatch):
    feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = tmp_path, None, True
    try:
        target = tmp_path / "v1" / "doc"
        mod.write(target, {"a": 1})
        assert not list(tmp_path.rglob("*.tmp"))
        assert target.read_text(encoding="utf-8") == '{"a":1}'

        def boom(src, dst):
            raise OSError("killed")
        monkeypatch.setattr(mod.os, "replace", boom)
        with pytest.raises(OSError):
            mod.write(target, {"a": 2})
        assert target.read_text(encoding="utf-8") == '{"a":1}'
    finally:
        feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = None, None, True


def _news_sealer(monkeypatch):
    import os
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import gheymat_seal as gs
    sealer = gs.Sealer(os.urandom(32), Ed25519PrivateKey.generate())
    monkeypatch.setattr(mod.Sealer, "from_env", classmethod(lambda cls: sealer))
    return sealer


def test_news_only_without_sealer_returns_4(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mod.Sealer, "from_env", classmethod(lambda cls: None))
    try:
        assert mod.news_only(tmp_path) == 4
    finally:
        feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = None, None, True
    assert "news:" in capsys.readouterr().err


def test_news_only_reports_refreshed_only_when_the_check_time_advances(tmp_path, monkeypatch, capsys):
    _news_sealer(monkeypatch)
    stamp = {"t": "2026-11-09T02:30:00Z"}
    mode = {"refresh": False}

    def fake_publish(write_doc, load_doc, **kw):
        prev = load_doc(mod.gheymat_news.LOGICAL)
        if mode["refresh"]:
            write_doc(mod.gheymat_news.LOGICAL, {"generatedAt": stamp["t"], "checkedAt": stamp["t"], "items": []})
        else:
            write_doc(mod.gheymat_news.LOGICAL, prev or {"generatedAt": stamp["t"], "checkedAt": stamp["t"], "items": []})
    monkeypatch.setattr(mod.gheymat_news, "publish", fake_publish)
    try:
        assert mod.news_only(tmp_path) == 0
        assert capsys.readouterr().out.strip() == "news: refreshed"
        assert mod.news_only(tmp_path) == 0
        assert capsys.readouterr().out.strip() == "news: unchanged"
        mode["refresh"], stamp["t"] = True, "2026-11-09T03:00:00Z"
        assert mod.news_only(tmp_path) == 0
        assert capsys.readouterr().out.strip() == "news: refreshed"
        monkeypatch.setattr(mod.gheymat_news, "publish", lambda *a, **k: 1 / 0)
        assert mod.news_only(tmp_path) == 5
        assert "ZeroDivisionError" in capsys.readouterr().err
    finally:
        feed_publish._DIST_ROOT, feed_publish.SEALER, feed_publish.PLAIN_ALSO = None, None, True


def _eur(buy, sell):
    return {"code": "eur", "buy": buy, "sell": sell}


def test_bonbast_eur_row_ignores_other_sources():
    results = [
        {"source": "hansha", "rates": [_eur(300000, 300200)]},
        {"source": "bonbast", "rates": [_eur(294600, 294800)]},
    ]
    row = feed_sources.bonbast_eur_row(results)
    assert row["buy"] == 294600 and row["sell"] == 294800


def test_bonbast_eur_row_missing_without_that_source_or_a_usable_row():
    assert feed_sources.bonbast_eur_row([{"source": "hansha", "rates": [_eur(300000, 300200)]}]) is None
    assert feed_sources.bonbast_eur_row([{"source": "bonbast", "rates": [_eur(None, None)]}]) is None


def test_cross_rate_pivot_prefers_the_run_own_bonbast_eur():
    results = [{"source": "hansha", "rates": [_eur(300000, 300200)]},
               {"source": "bonbast", "rates": [_eur(294600, 294800)]}]
    row = feed_sources.cross_rate_pivot(None, results, [], 0.0, fetch=lambda *a, **k: pytest.fail("no extra fetch"))
    assert row["sell"] == 294800


def test_cross_rate_pivot_fetches_bonbast_when_the_run_had_only_the_other_source(monkeypatch):
    monkeypatch.setattr(mod.live_guard, "effective_order", lambda order, *a, **k: list(order))
    fetched = []

    def fake(name, session, instruments):
        fetched.append(name)
        return {"source": "bonbast", "fetchedAt": "x", "rates": [_eur(294600, 294800)]}

    row = feed_sources.cross_rate_pivot(None, [{"source": "hansha", "rates": [_eur(300000, 300200)]}], [], 0.0, fetch=fake)
    assert fetched == ["bonbast"] and row["sell"] == 294800


def test_cross_rate_pivot_is_none_when_bonbast_is_blocked(monkeypatch):
    monkeypatch.setattr(mod.live_guard, "effective_order", lambda order, *a, **k: [])
    assert feed_sources.cross_rate_pivot(None, [{"source": "hansha", "rates": [_eur(300000, 300200)]}], [], 0.0) is None
