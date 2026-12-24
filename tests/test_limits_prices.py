import importlib.util
import json
import math
import random
from datetime import datetime, timezone
from statistics import median
from types import SimpleNamespace

import pytest

import archive_store
import crypto_history as ch
import crypto_markets as cm
import headline_log
import live_close as lc
import metal_closes as mc
import price_check as pc

KEY = (bytes(range(32)),)


def test_the_limits_do_not_drift():
    assert (mc.MAX_SPREAD_RATIO, mc.MAX_LEVEL_RATIO, mc.LEVEL_WINDOW, mc.SPIKE_MOVE, mc.SPIKE_RUN) == (1.5, 1.5, 5, 0.1, 3)
    assert (mc.JOIN_MIN_OVERLAP, mc.JOIN_SEAM_DAYS, lc.MAX_DAYS) == (14, 7, 1096)
    assert (pc.MAX_ROWS, pc.MAX_AGE, pc.MAX_FACTOR, pc.TIMEOUT, pc.ROLLING, pc.CLOSE) == (5000, 900, 2, (3, 4), 20, 0.02)
    assert (cm.CAPS_SECONDS, cm.CAPS_TIMEOUT, cm.CAPS_GAP) == (86400, 5.0, 0.2)
    assert (ch.DAY, ch.WEEK, ch.OKX_PAGES, ch.FRESH_DAYS, ch.DEEP_DAYS) == (1440, 10080, 10, 1, 1500)
    assert (ch.SPLICE_TOLERANCE, ch.LIVE_TOLERANCE) == (0.03, 0.15)
    assert (ch.DEEP_PER_RUN, ch.DEEP_FAILURES, ch.FALLBACK_PER_RUN) == (5, 2, 3)


def test_live_values_need_a_known_code_kind_and_price():
    rates = [{"code": "gram", "kind": "gold", "price": 5}, {"code": "usd", "kind": "coin", "sell": 5},
             {"code": "ounce", "kind": "currency", "price": 5}, "text", {"code": "azadi", "kind": "coin", "buy": 4, "sell": 0},
             {"code": "half", "kind": "coin", "buy": None, "sell": 6}, {"code": "gerami", "kind": "coin"}]
    assert mc.live_values(rates) == {"gram": {"price": 5.0}, "azadi": {"buy": 4, "sell": None}, "half": {"buy": None, "sell": 6}}


def test_closed_points_skip_unknown_codes_and_broken_values():
    records = [{"date": "2026-01-01", "codes": {"gram": {"price": 5}, "usd": {"price": 5}, "half": "text"}}]
    got = mc.closed_points(records, "2026-01-02")
    assert got["gram"] == [{"date": "2026-01-01", "price": 5}] and set(got) == set(mc.CODES) and got["half"] == []


def test_a_level_is_compared_with_five_days_on_each_side():
    rng = random.Random(8)
    for _ in range(40):
        prices = [rng.choice([60, 100, 100, 120, 155, 170]) for _ in range(16)]
        for i, price in enumerate(prices):
            ref = median(p for j, p in enumerate(prices) if 0 < abs(j - i) <= 5)
            assert mc._off_level(prices, i) is (max(price / ref, ref / price) > 1.5)


def test_a_level_needs_two_neighbours():
    assert mc._off_level([100, 900], 1) is False
    assert mc._off_level([100, 900, 100], 1) is True
    assert mc._off_level([100, 150, 100], 1) is False


DAYS = [f"2026-01-0{n}" for n in range(1, 8)]


def spike(own, first, last, others=()):
    series = {"own": dict(zip(DAYS, own))}
    series |= {str(n): dict(zip(DAYS, other)) for n, other in enumerate(others)}
    return mc._spike_run("own", DAYS[:len(own)], first, last, series)


@pytest.mark.parametrize("own, first, last, found", [
    ([100, 130, 100], 1, 1, True), ([100, 70, 100], 1, 1, True), ([1000, 100, 130, 101], 2, 2, True),
    ([100, 120, 150], 1, 1, False), ([100, 130, 130], 1, 1, False), ([100, 105, 70], 1, 1, False),
    ([100, 130, 125], 1, 1, False), ([100, 130, 101, 131, 100], 1, 3, False), ([100, 130, 131, 101], 1, 2, True),
    ([100, 130, 101, 60], 1, 2, False),
])
def test_a_spike_leaves_and_returns(own, first, last, found):
    assert spike(own, first, last) is found


def test_a_move_at_the_limit_is_not_a_spike(monkeypatch):
    monkeypatch.setattr(mc, "SPIKE_MOVE", abs(math.log(150 / 200)))
    assert spike([100, 200, 150], 1, 1) is False
    monkeypatch.setattr(mc, "SPIKE_MOVE", math.log(150 / 100))
    assert spike([100, 200, 150, 50], 1, 2) is False


@pytest.mark.parametrize("others, found", [
    ([[100, 200, 100]], False), ([[100, 199, 100]], True), ([[100, 50, 100]], True), ([[100]], True),
    ([[100], [100, 200, 100]], False), ([[100, 100, 100]], True),
])
def test_a_move_shared_by_other_coins_is_real(others, found):
    assert spike([100, 400, 100], 1, 1, others) is found


def dropped_spikes(own):
    series, dropped = {"own": dict(zip(DAYS, own))}, []
    mc._drop_spikes(series, dropped)
    assert set(series["own"]) == set(DAYS[:len(own)]) - {d for d, _, _ in dropped}
    return sorted(DAYS.index(d) for d, _, _ in dropped)


def test_spikes_of_one_to_three_days_are_dropped():
    assert dropped_spikes([100, 200, 100, 100]) == [1]
    assert dropped_spikes([100, 200, 200, 200, 100]) == [1, 2, 3]
    assert dropped_spikes([100, 200, 200, 200, 200, 100]) == []


def test_the_screen_limits():
    quotes = {"a": {"emami": (100, 150), "azadi": (100, 151), "half": (100, 100), "quarter": (110, 100)}}
    dropped = []
    series, buys = mc._screen(quotes, dropped)
    assert series == {"emami": {"a": 150}, "azadi": {}, "half": {"a": 100}, "quarter": {"a": 100}, "gerami": {}}
    assert buys == {("a", "emami"): 100, ("a", "half"): 100}
    assert dropped == [("a", "azadi", "mismatch")]


def closes(first, count, price=100.0):
    return [{"date": f"2026-{1 + n // 28:02d}-{1 + n % 28:02d}", "price": price} for n in range(first, first + count)]


def test_a_join_needs_fourteen_shared_days():
    recorded = closes(20, 20)
    older = closes(0, 34)
    joined = mc.join(recorded, older)
    assert len(joined) == 40 and [p.get("backfill") for p in joined[19:21]] == [True, None]
    assert mc.join(recorded, closes(0, 33)) is recorded
    assert mc.join([], older) == []


def test_joined_closes_read_both_records(tmp_path):
    def day_records(points):
        return [{"date": p["date"], "codes": {"azadi": {"sell": 100}}} for p in points]

    archive_store.write(str(tmp_path), mc.NAME, day_records(closes(20, 20)), 0)
    archive_store.write(str(tmp_path), mc.BACKFILL_NAME, day_records(closes(0, 34)), 0)
    got = mc.joined(str(tmp_path), "2026-12-01")
    assert set(got) == set(mc.SOURCE_KEYS) and len(got["azadi"]) == 40 and got["emami"] == []
    empty = SimpleNamespace(load=lambda *a: [])
    assert mc.joined(str(tmp_path), "2026-12-01", store=empty)["azadi"] == []
    assert mc.joined(None, "2026-12-01") == {}


def test_a_failed_run_writes_nothing():
    lines = []
    broken = SimpleNamespace(load=lambda *a: 1 / 0)
    assert mc.run("dir", [], datetime(2026, 1, 1, tzinfo=timezone.utc), None, None, lines.append, broken) == 0
    assert lines == ["history: gold and coin closes skipped: ZeroDivisionError"]


def test_the_backfill_command(tmp_path):
    assert mc.as_daily([{"date": "d", "codes": {"half": {"buy": 1, "sell": 2}}}]) == {"codes": {"half": {"d": [1, 2]}}}
    with pytest.raises(SystemExit):
        mc.main([])


def test_a_close_file_is_plain_sorted_json():
    assert headline_log.unseal(KEY, lc._encrypt(KEY, {"b": {"y": 1.0, "x": 2.0}, "a": {}})) == b'{"a":{},"b":{"x":2.0,"y":1.0}}'


@pytest.mark.parametrize("data", [[1], {"d": 5}, {"d": {"usd": 0}}, {"d": {"usd": 5, "eur": "text"}}])
def test_a_close_file_of_another_shape_is_refused(data):
    with pytest.raises(lc.StoreError):
        lc._decrypt(KEY, headline_log.seal(KEY, json.dumps(data).encode()))


def sealed(path, data):
    path.write_bytes(lc._encrypt(KEY, data))


def test_loading_a_close_file(tmp_path):
    lines = []
    path, backup = tmp_path / "file", tmp_path / "file.corrupt"
    assert lc._load(path, KEY, lines.append) == ({}, False)
    assert lc._load(tmp_path, KEY, lines.append) == (None, False)
    sealed(path, {"d": {"usd": 2.0}})
    assert lc._load(path, KEY, lines.append) == ({"d": {"usd": 2.0}}, False)
    sealed(backup, {"d": {"eur": 3.0}, "c": {"usd": 1.0}})
    assert lc._load(path, KEY, lines.append) == ({"d": {"usd": 2.0, "eur": 3.0}, "c": {"usd": 1.0}}, True)
    path.write_bytes(b"bad")
    assert lc._load(path, KEY, lines.append) == ({"d": {"eur": 3.0}, "c": {"usd": 1.0}}, True)
    assert lines == []
    backup.write_bytes(b"bad")
    assert lc._load(path, KEY, lines.append) == (None, False)
    backup.unlink()
    backup.symlink_to(tmp_path / "missing" / "file")
    assert lc._load(path, KEY, lines.append) == (None, False)
    backup.unlink()
    assert lc._load(path, KEY, lines.append) == ({}, False)
    assert backup.read_bytes() == b"bad" and len(lines) == 3


def test_recording_a_close(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(lc, "write_atomic", lambda path, data, fsync=False: calls.append(fsync) or path.write_bytes(data))
    assert lc.record(tmp_path, "d", {"usd": 0}, KEY) is False
    assert lc.record(tmp_path, "", {"usd": 1}, KEY) is lc.record(tmp_path, "d", {"usd": 1}, None) is False
    folder = tmp_path / "new" / "deep"
    assert lc.record(folder, "d", {"usd": 1}, KEY) is True and lc.record(folder, "e", {"usd": 1}, KEY) is True
    assert calls == [True, True]
    assert lc.read(folder, None) == {} and lc.read(folder, KEY) == {"d": {"usd": 1.0}, "e": {"usd": 1.0}}
    assert lc._current(folder / "none", KEY) is False


def test_old_days_make_room_for_the_new_one(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "MAX_DAYS", 1)
    data = {"a": {}, "b": {}}
    assert lc._trim(data, "a") is False
    assert lc._trim(data, "b") is True and data == {"b": {}}
    assert lc.read(tmp_path, KEY) == {}


def test_the_missing_key_warning_starts_unsent():
    spec = importlib.util.spec_from_file_location("fresh_live_close", lc.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._warned is False


@pytest.mark.parametrize("ours, price, status, ratio", [
    (100.0, 50.0, "scale", 0.5), (100.0, 200.0, "scale", 2.0), (100.0, 75.0, "ok", 0.75), (3.0, 4.0, "ok", 1.333333),
])
def test_a_sample_is_rounded_and_scaled(ours, price, status, ratio):
    assert pc.sample(7.9, ours, "ok", price) == [7, status, ratio, price, ours]
    assert pc.sample(7, 3.0, "ok", 4.12345)[3] == 4.12


NOON = 1798016400


def check_rows(ratios):
    return [[NOON + n, "ok", r, 1.0, 1.0] for n, r in enumerate(ratios)]


def test_a_summary_of_checks(monkeypatch):
    two = pc.summary(check_rows([1.0, 1.4]))
    assert (two["count"], two["median"], two["closeShare"]) == (2, 1.2, 0.0)
    assert two["spread"] == pytest.approx(0.6) and pc.summary(check_rows([1.0]))["spread"] is None
    assert pc.summary(check_rows([1.5, 1.5, 1.52, 1.4]))["closeShare"] == 0.75
    assert pc.summary(check_rows([1.0, 1.0, 1.0, 2.0, 2.0, 1.5]))["largest"] == {"at": NOON + 5, "deviation": 0.5}
    late = pc.summary(check_rows([1.0, 1.0, 2.0, 2.0, 2.0, 1.0]))["largest"]
    assert late == {"at": NOON + 5, "deviation": -0.5}
    monkeypatch.setattr(pc, "CLOSE", 0.25)
    assert pc.summary(check_rows([1.0, 1.0, 1.25]))["closeShare"] == 1.0


def test_price_ages_at_the_limit(monkeypatch):
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    doc = {"price": 100, "symbol": "XAU", "currency": "USD", "updatedAt": stamp.isoformat()}
    for age, fresh in ((900, True), (901, False), (-900, True), (-901, False)):
        monkeypatch.setattr(pc.time, "time", lambda age=age: stamp.timestamp() + age)
        assert (pc.pure_gram_share(doc) is not None) is fresh
    assert pc.recent(stamp.isoformat(), stamp.timestamp() + 900) is True
    assert pc.recent(stamp.isoformat(), stamp.timestamp() + 901) is False


def test_market_rows_round_the_change():
    row = {"symbol": "BTC-USDT", "high": 2, "low": 1, "volValue": 9.6, "last": 1.5, "changeRate": 0.0123456}
    got = cm.parse_second({"data": {"ticker": [row]}})
    assert got == {"btc": {"change24h": 1.23, "high24h": 2, "low24h": 1, "volume24h": 10, "last": 1.5}}


@pytest.mark.parametrize("value, shown", [(1.4, 1.0), (1234.6, 1235.0), (0.12345678, 0.123457)])
def test_toman_digits(value, shown):
    assert cm.toman_digits(value) == shown


def test_market_limits_are_inclusive(monkeypatch):
    monkeypatch.setattr(cm.usd_ticker, "SPREAD", 0.25)
    monkeypatch.setattr(cm, "CAPS_GAP", 0.25)
    for last, kept in ((125.0, True), (126.0, False)):
        stats = {"btc": {"change24h": 1, "high24h": 2, "low24h": 1, "volume24h": 1, "last": last}}
        assert (cm.build({"btc": 100.0}, (stats, {}), None, "now") is not None) is kept
        caps = cm.parse_caps({"data": [{"symbol": "BTC", "priceUsd": last, "rank": 1, "marketCapUsd": 5, "supply": 6}]},
                             {"btc": 100.0})
        assert caps == ({"btc": {"rank": 1, "marketCapUsd": 5, "supply": 6}} if kept else {})
    assert cm.parse_caps(None, {}) == {}


def test_caps_are_kept_in_a_new_or_existing_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "fetch_caps", lambda *a: {"btc": {"rank": 1}})
    doc = {"coins": [{"code": "btc", "usdPrice": 1.0}]}
    for folder in (tmp_path / "a" / "b", tmp_path):
        assert cm.with_caps(doc, folder, None, "key", 5.0) == {"coins": [{"code": "btc", "usdPrice": 1.0, "rank": 1}]}


STAMP = 1767225600


def test_candles_keep_small_positive_prices():
    prices = [0, 0.5, 2]
    want = [("2026-01-01", 0.5), ("2026-01-01", 2.0)]
    assert ch.parse_kraken({"result": {"X": [[STAMP, 0, 0, 0, p] for p in prices]}}) == want
    assert ch.parse_okx({"data": [[STAMP * 1000, 0, 0, 0, p, 0, 0, 0, "1"] for p in prices]}) == want
    assert ch.parse_deep({"code": "200000", "data": [[STAMP, 0, p] for p in prices]}) == want


def test_points_round_by_size_and_stop_before_the_day():
    got = ch.to_points([("2026-01-01", 1.23456), ("2026-01-02", 0.12345678), ("2026-01-03", 5)], "usd", {}, "2026-01-03")
    assert [p["price"] for p in got] == [1.23, 0.123457]
    weekly = ch.weekly_points([("2026-01-01", 2.0), ("2026-01-02", 3.0)], "usd", {}, "2026-01-08")
    assert weekly == [{"date": "2026-01-07", "price": 2.0}]


def test_merging_ignores_broken_old_points():
    good = {"date": "2026-01-01", "price": 1}
    assert ch.merge_points([{"price": 9}, "date", good], [{"date": "2026-01-01", "price": 2}]) == [good]


@pytest.mark.parametrize("old, precise, kept", [(0.123457, 0.12345678, 0.12345678), (1.234568, 1.23456789, 1.234568), (0.5, 0.12, 0.5)])
def test_only_small_rounded_prices_are_sharpened(old, precise, kept):
    assert ch.sharpen([{"date": "d", "price": old}], [{"date": "d", "price": precise}]) == [{"date": "d", "price": kept}]


def test_a_rebuilt_document_keeps_its_derived_points(monkeypatch):
    monkeypatch.setattr(ch.rebuild_long_history, "enabled", lambda: True)
    derived = [{"date": "2015-01-01", "price": 1}]
    assert ch.long_document("btc", [], {"derived": derived}, {"date": "2026-01-01"})["derived"] == derived
    assert ch.long_document("btc", [], None, {"date": "2026-01-01"})["derived"] == []


def test_splice_and_live_limits_are_inclusive(monkeypatch):
    monkeypatch.setattr(ch, "SPLICE_TOLERANCE", 0.25)
    monkeypatch.setattr(ch, "LIVE_TOLERANCE", 0.25)
    known = [{"date": "2026-01-01", "price": 100.0}]
    for price, fine in ((125.0, True), (126.0, False)):
        points = [{"date": "2026-01-01", "price": price}]
        assert ch.agrees(known, points) is fine
        assert ch.verified([], points, [("2026-01-01", price)], 100.0, "2026-01-02") is fine
    assert ch.verified([], points, [("2026-01-01", 100.0)], None, "2026-01-02") is False
    assert ch.is_fresh({"points": known}, "2026-01-02") is True
    assert ch.is_fresh({"points": known}, "2026-01-03") is ch.is_fresh(None, "2026-01-02") is False


class Pages:
    def __init__(self, *pages):
        self.pages, self.calls = list(pages), []

    def get(self, url, params, timeout):
        self.calls.append((dict(params), timeout))
        page = self.pages.pop(0)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: page)


def candles(count, first=0):
    return {"data": [[(STAMP - (first + n) * 86400) * 1000, 0, 0, 0, 2, 0, 0, 0, "1"] for n in range(count)]}


def test_candle_requests(monkeypatch):
    waits = []
    monkeypatch.setattr(ch.time, "sleep", waits.append)
    session = Pages({"code": "200000", "data": []})
    assert ch.fetch_deep(session, "btc", "2026-01-01", 0.1) == []
    assert session.calls == [({"type": "1day", "symbol": "BTC-USDT", "startAt": STAMP - 1500 * 86400, "endAt": STAMP}, 20)]
    session = Pages(candles(100), candles(99, 100))
    assert len(ch.fetch_okx(session, "BNB-USDT", 0.1)) == 199
    base = {"instId": "BNB-USDT", "bar": "1Dutc", "limit": 100}
    assert [c for c, _ in session.calls] == [base, {**base, "after": (STAMP - 99 * 86400) * 1000}]
    session = Pages(*[candles(100)] * 11)
    ch.fetch_okx(session, "BNB-USDT", 0.1)
    assert len(session.calls) == 10


def test_weekly_points_stop_before_the_first_daily_point(monkeypatch):
    written = {}
    monkeypatch.setattr(ch, "long_document", lambda code, points, old, first: points)
    coarse = [{"date": d, "price": 1} for d in ("2026-01-01", "2026-01-02")]
    ch.write_long_history(lambda key: None, written.__setitem__, "btc", coarse, {"date": "2026-01-02"})
    assert written == {"v1/longhistory/btc": coarse[:1]}
    ch.write_long_history(lambda key: None, written.__setitem__, "eth", coarse[1:], {"date": "2026-01-02"})
    assert list(written) == ["v1/longhistory/btc"]


def coin(code, kind="crypto"):
    return {"code": code, "kind": kind, "quote": "usd"}


@pytest.fixture
def history(monkeypatch):
    seen = SimpleNamespace(loaded=[], deep=[], paces=set())

    def go(codes, replies=()):
        answers = iter(replies)
        rows = [("2026-01-01", 2.0)]
        monkeypatch.setattr(ch, "fetch_kraken", lambda session, pair, interval, pace: seen.paces.add(pace) or rows)
        monkeypatch.setattr(ch, "fetch_okx", lambda session, inst, pace: rows)
        monkeypatch.setattr(ch, "fetch_deep", lambda session, code, today, pace: seen.deep.append(code) or next(answers, []))
        return ch.run(None, codes, {}, lambda key: seen.loaded.append(key), lambda key, doc: None, "2026-01-02")
    return go, seen


def test_only_known_crypto_codes_are_fetched(history):
    go, seen = history
    assert go([coin("btc"), coin("bnb"), coin("none"), coin("eth", "currency")]) == 2
    assert [k for k in seen.loaded if "/history/" in k] == ["v1/history/btc", "v1/history/bnb"]
    assert seen.paces == {0.5}


def test_five_coins_are_deepened_in_a_run(history):
    go, seen = history
    go([coin(c) for c in list(ch.PAIRS)[:5] + list(ch.PAIRS)[6:9]])
    assert len(seen.deep) == 5


def test_two_failures_in_a_row_stop_the_deepening(history):
    go, seen = history
    go([coin(c) for c in list(ch.PAIRS)[:5]], [None, [], None, None])
    assert seen.deep == list(ch.PAIRS)[:4]
