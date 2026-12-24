import datetime
import math

import cadence
import rate_checks as rc

TEHRAN = datetime.timezone(datetime.timedelta(hours=3, minutes=30))


def at(day, hour, minute=0, second=0):
    return int(datetime.datetime(2026, 11, day, hour, minute, second, tzinfo=TEHRAN).timestamp())


def rows(sells):
    return [{"code": f"c{i}", "kind": "currency", "sell": s} for i, s in enumerate(sells)]


def test_a_move_of_six_percent_is_apart():
    now = [100.0] * 12
    now[0] = 106.0
    assert rc.apart(rows([100.0] * 12), rows(now)) == 1


def test_a_move_exactly_at_the_limit_is_not_apart(monkeypatch):
    now = [100.0] * 12
    now[0] = 110.0
    monkeypatch.setattr(rc, "APART", math.log(110.0 / 100.0))
    assert rc.apart(rows([100.0] * 12), rows(now)) == 0


def test_moves_are_ratios_whatever_the_price_level():
    before = [10.0 ** (i % 6 + 1) for i in range(12)]
    assert rc.apart(rows(before), rows([s * 1.01 for s in before])) == 0


def test_a_previous_document_stays_fresh_for_exactly_half_an_hour():
    previous = {"rates": rows([100.0] * 12)}
    assert rc.line(previous, rows([100.0] * 12), 1800) == "rates check: crossed=0 apart=0"
    assert rc.line(previous, rows([100.0] * 12), 1801) == "rates check: crossed=0 apart=n/a"


def test_prices_below_one_still_count_as_prices():
    assert rc.crossed([{"code": "a", "buy": 0.9, "sell": 0.5}]) == 1


def test_hot_period_is_two_minutes():
    assert cadence.HOT_SECONDS == 120


def test_next_day_open_is_the_first_whole_hour_after_now():
    assert cadence.next_day_open(at(14, 7, 30)) == at(14, 8)
    assert cadence.next_day_open(at(14, 8)) == at(14, 9)
    assert cadence.next_day_open(at(14, 8, 30)) == at(14, 9)
    assert cadence.next_day_open(at(14, 7, 59, 59)) == at(14, 8)
    assert cadence.next_day_open(at(19, 13, 10)) == at(21, 8)


def test_next_day_open_gives_up_at_the_horizon():
    assert cadence.next_day_open(at(20, 10), horizon_hours=2) == at(20, 13)
