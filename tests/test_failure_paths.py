import base64
from datetime import date, datetime, timedelta, timezone

import pytest
import requests

import archive_store
import crypto_markets
import gheymat_signals
import metal_closes
import news_icons
import feed_history
import feed_sources
from test_verify_sealed import DIRECT, publish, run, snapshot


def page(low):
    return {f"c{i}": (low + i, low + i + 1) for i in range(20)}


def test_archive_days_before_a_failed_download_are_kept(capsys):
    daily = {"codes": {}}

    def fetch(day):
        if day == "2020-01-08":
            raise requests.ConnectionError("down")
        return day, page(int(day[-2:]))

    assert feed_history.fill_days(None, daily, ["2020-01-10", "2020-01-09", "2020-01-08", "2020-01-07"], 0, fetch) == 2
    assert sorted(daily["codes"]["c0"]) == ["2020-01-09", "2020-01-10"]
    assert "archive 2020-01-08: ConnectionError" in capsys.readouterr().err


@pytest.mark.parametrize("shown,values", [("2020-01-09", page(1)), ("2020-01-10", dict(list(page(1).items())[:19]))])
def test_an_archive_page_for_another_day_or_with_few_rows_is_refused(shown, values):
    daily = {"codes": {}}
    assert feed_history.fill_days(None, daily, ["2020-01-10"], 0, lambda day: (shown, values)) == 0
    assert daily["codes"] == {}


def test_an_archive_row_without_any_price_is_not_stored():
    daily = {"codes": {"a": {"2020-01-01": [1, 2]}}}
    feed_history.merge_day(daily, "2020-01-02", {"a": (None, None), "b": (None, 4)})
    assert daily["codes"] == {"a": {"2020-01-01": [1, 2]}, "b": {"2020-01-02": [None, 4]}}


class Page:
    def __init__(self, text):
        self.text = text

    def post(self, url, **kwargs):
        return self

    def raise_for_status(self):
        pass


def test_a_challenge_page_is_not_read_as_an_empty_archive():
    with pytest.raises(SystemExit):
        feed_sources.fetch_archive(Page('<script src="/cdn-cgi/challenge-platform"></script>'), "2020-01-10")
    assert feed_sources.fetch_archive(Page("<p>2020-01-10</p>"), "2020-01-10") == ("2020-01-10", {})


def test_missing_days_are_the_recent_ones_without_a_close():
    today = datetime.now(timezone.utc).date()
    day = lambda n: (today - timedelta(days=n)).isoformat()
    assert feed_history.recent_missing_dates({"codes": {"usd": {day(2): [1, 2]}}}, 3) == [day(1), day(3)]


@pytest.mark.parametrize("change,args", [({"rates": {}}, ()), ({}, ("--expect-rates", str(len(DIRECT) + 1)))])
def test_the_gate_refuses_a_snapshot_without_the_expected_rates(tmp_path, monkeypatch, capsys, change, args):
    publish(tmp_path, {**snapshot(), **change})
    code, text = run(monkeypatch, capsys, tmp_path, *args)
    assert code == 1 and "not deploying" in text


def test_unreadable_macro_values_are_dropped():
    text = "date,X\n2026-01-01\n2026-01-02,abc\n2026-01-03,inf\n2026-01-04,nan\n2026-01-05,7.5\n"
    assert gheymat_signals.parse_fred_csv(text) == [(date(2026, 1, 5), 7.5)]


def test_an_oversized_macro_file_is_refused():
    class Huge:
        status_code, text = 200, "date,X\n2026-01-05,7.5\n" + " " * gheymat_signals.MAX_BYTES

        def get(self, url, timeout=None):
            return self

    with pytest.raises(RuntimeError, match="too large"):
        gheymat_signals.fetch_fred("X", Huge())


def test_a_coin_without_a_readable_change_is_left_out():
    row = {"high_24h": "110", "low_24h": "90", "quote_volume": "7", "last": "100"}
    rows = [{**row, "currency_pair": "BTC_USDT", "change_percentage": "n/a"},
            {**row, "currency_pair": "SOL_USDT", "change_percentage": "1"}]
    assert set(crypto_markets.parse_third(rows)) == {"sol"}


def test_broken_market_caps_are_left_out():
    good = {"symbol": "SOL", "priceUsd": "10", "rank": "5", "marketCapUsd": "100", "supply": "10"}
    prices = {"sol": 10.0, "btc": 100.0}
    assert set(crypto_markets.parse_caps({"data": [{**good, "symbol": "BTC", "rank": None}, "x", good]}, prices)) == {"sol"}
    assert crypto_markets.parse_caps({"error": "limit"}, prices) == {}


def test_coin_closes_come_from_the_saved_records(tmp_path):
    assert metal_closes.joined(None, "2026-11-20") == {}
    for day in ("2026-11-18", "2026-11-20"):
        record = {"date": day, "codes": {"azadi": {"buy": 5, "sell": 6}, "gram": {"price": 3.0}}}
        archive_store.append(str(tmp_path), metal_closes.NAME, record, lambda *_: None)
    closes = metal_closes.joined(str(tmp_path), "2026-11-20")
    assert [(p["date"], p["price"]) for p in closes["azadi"]] == [("2026-11-18", 6.0)]
    assert closes["emami"] == []


def test_a_single_coin_spike_is_dropped_without_other_coins_to_compare():
    days = [f"2026-01-{d:02d}" for d in range(1, 8)]
    raw = {day: {"emami1": {"buy": 100 + i, "sell": 101 + i}} for i, day in enumerate(days)}
    raw[days[3]] = {"emami1": {"buy": 130, "sell": 131}}
    records, dropped = metal_closes.clean(raw)
    assert dropped == [(days[3], "emami", "spike")]
    assert days[3] not in [r["date"] for r in records]


def test_a_failed_icon_download_is_remembered_and_keeps_the_old_icon(tmp_path, monkeypatch):
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", base64.b64encode(bytes(range(32))).decode())
    now = datetime(2026, 11, 9, tzinfo=timezone.utc)
    url = "https://a.example/x"
    calls = []

    def fetch(host):
        calls.append(host)
        if len(calls) > 1:
            raise OSError("down")
        return b"icon"

    first = news_icons.refresh(str(tmp_path), [url], now, fetch)
    later = now + news_icons.HIT_TTL
    assert first and news_icons.refresh(str(tmp_path), [url], later, fetch) == first
    news_icons.refresh(str(tmp_path), [url], later, fetch)
    assert len(calls) == 2
    assert news_icons.refresh(None, [url], now, fetch) == {}
