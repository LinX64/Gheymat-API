import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import rate_checks as rc


def rows(count=12, factor=1.0, kind="currency"):
    return [{"code": f"c{i}", "kind": kind, "buy": round((1000 + i) * factor) - 2, "sell": round((1000 + i) * factor)}
            for i in range(count)]


def test_uniform_move_counts_nothing():
    assert rc.apart(rows(), rows(factor=1.08)) == 0


def test_one_row_moving_alone_is_counted():
    now = rows()
    now[3] = {**now[3], "sell": round(now[3]["sell"] * 1.08)}
    assert rc.apart(rows(), now) == 1
    now[5] = {**now[5], "sell": round(now[5]["sell"] * 0.9)}
    assert rc.apart(rows(), now) == 2


def test_small_moves_are_not_counted():
    now = rows()
    now[3] = {**now[3], "sell": round(now[3]["sell"] * 1.04)}
    assert rc.apart(rows(), now) == 0


def test_too_few_shared_rows_gives_none():
    assert rc.apart(rows(9), rows(9)) is None
    assert rc.apart(rows(12), rows(12)[:9]) is None
    assert rc.apart(rows(12, kind="gold"), rows(12, kind="gold")) is None
    assert rc.apart(rows(10), rows(10)) == 0


def test_unusable_rows_are_skipped():
    before = rows(14)
    now = rows(14)
    now[0] = {**now[0], "sell": None}
    now[1] = {**now[1], "sell": True}
    now[2] = {**now[2], "sell": "1002"}
    before[3] = {**before[3], "sell": 0}
    assert rc.apart(before + ["junk"], now) == 0
    assert rc.apart(before[:13], now) is None


def test_crossed():
    rates = [{"code": "a", "buy": 11, "sell": 10}, {"code": "b", "buy": 9, "sell": 10},
             {"code": "c", "buy": 10, "sell": 10}, {"code": "d", "buy": None, "sell": 10},
             {"code": "e", "buy": 12, "sell": None}, {"code": "f", "buy": True, "sell": 0.5},
             {"code": "g", "buy": "12", "sell": 10}, {"code": "h", "buy": 5, "sell": 0}]
    assert rc.crossed(rates) == 1
    assert rc.crossed(rates + [None, "x", 3]) == 1


def test_line():
    previous = {"rates": rows()}
    now = rows(factor=1.08)
    now[2] = {**now[2], "buy": now[2]["sell"] + 5}
    assert rc.line(previous, now, 60.0) == "rates check: crossed=1 apart=0"
    assert rc.line(previous, now, rc.FRESH_SECONDS + 1.0) == "rates check: crossed=1 apart=n/a"
    assert rc.line(None, now, None) == "rates check: crossed=1 apart=n/a"
    assert rc.line({"rates": "x"}, rows(), 60.0) == "rates check: crossed=0 apart=n/a"
    assert rc.line({"rates": rows(5)}, rows(), 60.0) == "rates check: crossed=0 apart=n/a"
