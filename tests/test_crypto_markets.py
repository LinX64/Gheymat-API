import crypto_markets as cm
import usd_ticker
import verify_sealed

SECOND = {"data": {"ticker": [{"symbol": "BTC-USDT", "high": "110", "low": "90", "volValue": "1000.4",
                               "changeRate": "0.0204", "last": "100"},
                              {"symbol": "ETH-USDT", "high": None, "low": "1", "volValue": "1", "changeRate": "0"}]}}
THIRD = [{"currency_pair": "BTC_USDT", "high_24h": "111", "low_24h": "89", "quote_volume": "500", "change_percentage": "2.1",
          "last": "100"},
         {"currency_pair": "SOL_USDT", "high_24h": "12", "low_24h": "8", "quote_volume": "7", "change_percentage": "-3",
          "last": "10"}]


def test_rows_prefer_the_second_feed():
    stats = (cm.parse_second(SECOND), cm.parse_third(THIRD))
    doc = cm.build({"btc": 100.5, "sol": 10.0, "eth": 1.0}, stats, 200000, "t")
    assert doc["fetchedAt"] == "t"
    assert doc["coins"] == [
        {"code": "btc", "usdPrice": 100.5, "change24h": 2.04, "high24h": 110.0, "low24h": 90.0, "volume24h": 1000,
         "tomanPrice": 20100000.0},
        {"code": "sol", "usdPrice": 10.0, "change24h": -3.0, "high24h": 12.0, "low24h": 8.0, "volume24h": 7,
         "tomanPrice": 2000000.0},
    ]


def test_garbage_and_empty_feeds_publish_nothing():
    for bad in (None, {}, "x", {"data": {"ticker": None}}, [1]):
        assert cm.parse_second(bad) == {} and cm.parse_third(bad) == {}
    assert cm.build({"btc": 1.0}, ({}, {}), None, "t") is None


def test_fetch_collects_stats_without_changing_prices(monkeypatch):
    monkeypatch.setattr(usd_ticker, "primary_prices", lambda session, deadline: {})
    monkeypatch.setattr(usd_ticker, "get_json", lambda session, url, timeout:
                        SECOND if url == usd_ticker.SECOND_URL else THIRD)
    stats = ({}, {})
    assert usd_ticker.fetch(None, stats) == usd_ticker.fetch(None)
    assert set(stats[0]) == {"btc"} and set(stats[1]) == {"btc", "sol"}


def test_the_new_document_is_claimed_by_the_site_check():
    assert "crypto/markets" in verify_sealed.relative_logicals(["core"], {"btc"})


def test_a_feed_far_from_the_price_is_ignored_and_cheap_coins_keep_a_toman_price():
    stats = (cm.parse_second(SECOND), cm.parse_third(THIRD))
    assert cm.build({"btc": 200.0}, stats, None, "t") is None
    assert cm.toman_digits(0.3096342) == 0.309634
    rows = [{"currency_pair": "SHIB_USDT", "high_24h": "4e-06", "low_24h": "3e-06", "quote_volume": "9",
             "change_percentage": "1", "last": "3.1e-06"}]
    doc = cm.build({"shib": 3.1e-06}, ({}, cm.parse_third(rows)), 100000, "t")
    assert doc["coins"][0]["tomanPrice"] == 0.31
