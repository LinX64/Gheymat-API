from datetime import datetime, timezone

import pytest

import accuracy_report
import feed_history
import feed_sources
import live_notify
import news_archive
import news_days
import price_story
import publish_loop
import rate_checks
import telegram_rates

FIRST = datetime(2026, 1, 1, 20, 29, 59, tzinfo=timezone.utc)
SECOND = datetime(2026, 1, 1, 20, 30, tzinfo=timezone.utc)
NOW = datetime(2026, 1, 5, tzinfo=timezone.utc)
TIMES = ("2026-01-01T20:29:59Z", "2026-01-02T00:00:00+03:30", "2026-01-01T20:29:59", " 2026-01-01T20:29:59Z ",
         "2026-01-01Z", "later", None, 5)
INF, HUGE = float("inf"), 10 ** 400
NUMBERS = (None, True, 0, -1, 0.5, float("nan"), INF, HUGE, "12")


@pytest.mark.parametrize("read,found", [
    (live_notify._tehran_day, ["2026-01-01", "2026-01-02"] + [None] * 6),
    (news_days.day_key, ["2026-01-01", "2026-01-02", None, "2026-01-01"] + [None] * 4),
    (news_archive._parse, [FIRST, SECOND, None, FIRST] + [None] * 4),
    (lambda text: telegram_rates._observed(text, NOW), [FIRST, SECOND] + [NOW] * 6),
])
def test_each_reader_keeps_its_rule_for_odd_times(read, found):
    assert [read(text) for text in TIMES] == found


def outcome(read, value):
    try:
        return read(value)
    except (ValueError, OverflowError) as error:
        return type(error)


@pytest.mark.parametrize("read,found", [
    (lambda v: live_notify._sell({"sell": v}), [None] * 4 + [0.5, None, INF, OverflowError, None]),
    (lambda v: telegram_rates._value({"sell": v}), [None] * 4 + [0, None, OverflowError, HUGE, None]),
    (lambda v: price_story.values([{"code": code, "sell": v} for code in price_story.CODES]),
     [None] * 4 + [[0] * 4, ValueError, OverflowError, [HUGE] * 4, None]),
    (lambda v: rate_checks.crossed([{"buy": v, "sell": 0.1}]), [0] * 4 + [1, 0, 1, 1, 0]),
    (lambda v: publish_loop.is_recent(v, 1), [False, False, True, True, True] + [False] * 4),
    (lambda v: accuracy_report.cross_check({"usd": {"d": [None, 5]}}, {"d": {"usd": v}})["compared"],
     [0] * 4 + [1, 0, 1, 1, 0]),
    (lambda v: feed_sources._sell_of({"sell": v}), [None] * 4 + [0.5, None, INF, HUGE, None]),
    (lambda v: feed_sources._shared_usable({"sell": 1, "buy": v}), [False] * 2 + [True] * 6 + [False]),
    (lambda v: feed_history.live_prices_for([{"code": "usd", "kind": "coin", "sell": v}], {"codes": {"usd": {}}}),
     [{}] * 4 + [{"usd": 0.5}, {}, {"usd": INF}, {}, {}]),
    (lambda v: feed_history.crypto_prices_for([{"code": "btc", "kind": "crypto", "price": v}]),
     [{}] * 4 + [{"btc": 0.5}, {}, {"btc": INF}, OverflowError, {}]),
])
def test_each_reader_keeps_its_rule_for_odd_numbers(read, found):
    assert [outcome(read, value) for value in NUMBERS] == found
