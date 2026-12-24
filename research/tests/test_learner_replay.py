import math
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import learner_replay as lr


def points(days, change=None):
    first = date(2020, 1, 1)
    out = [{"date": (first + timedelta(days=i)).isoformat(), "price": 100 * math.exp(0.03 * math.sin(i * i))}
           for i in range(days)]
    if change is not None:
        for p in out[change:]:
            p["price"] *= 3
    return out


def test_later_prices_never_change_earlier_rows_or_weights():
    cut = 1500
    base, moved = lr.code_rows(("usd", points(1700))), lr.code_rows(("usd", points(1700, cut)))
    edge = (date(2020, 1, 1) + timedelta(days=cut)).isoformat()
    early = [r for r in base if (date.fromisoformat(r["day"]) + lr.WEEK).isoformat() < edge]
    assert len(early) > 20 and early == moved[:len(early)]
    a, b = (lr.fl.weights_by_week(lr.weeks_of(rows), lr.fl.EQUAL) for rows in (base, moved))
    assert all(a[r["day"]] == b[r["day"]] for r in early)


def test_the_study_runs_end_to_end():
    rows = [r for code in ("usd", "eur") for r in lr.code_rows((code, points(1700)))]
    out = lr.study(rows)
    assert out["codes"] == 2 and out["all"]["weeks"] == out["earlier"]["weeks"] + lr.FINAL_WEEKS
    assert out["final"]["gains"]["rangeVsdefault"]["low"] <= out["final"]["gains"]["rangeVsdefault"]["high"]
    for part in lr.fl.PARTS:
        assert sum(out["start"][part].values()) == pytest.approx(1, abs=0.02)


def test_a_worse_part_starts_from_equal_weights():
    final = {part: {n: v for n, v in zip(lr.fl.EXPERTS, (0.4, 0.3, 0.1, 0.2))} for part in lr.fl.PARTS}
    means = {"means": {"learner": {"range": 1.0, "middle": 2.0}, "default": {"range": 1.1, "middle": 1.9}}}
    assert lr.starting_weights(means, final) == {"range": final["range"], "middle": lr.fl.EQUAL["middle"]}
