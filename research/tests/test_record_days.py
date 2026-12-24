import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import record_days as rd

fc, lp = rd.fc, rd.lp
THURSDAY, FRIDAY, SATURDAY, SUNDAY, MONDAY = (date(2026, 1, 1) + timedelta(days=n) for n in range(5))


def tehran(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=lp.TEHRAN).astimezone(timezone.utc)


def half_hours(first, last, price):
    moment, out = tehran(first, 0, 15), {}
    while moment <= tehran(last, 23, 45):
        out[moment] = price(moment.astimezone(lp.TEHRAN))
        moment += timedelta(minutes=30)
    return out


def coin_price(local):
    level = {THURSDAY: 100, FRIDAY: 100, SATURDAY: 102, SUNDAY: 102, MONDAY: 105}
    return level[local.date()] if local.hour >= 11 else level.get(local.date() - rd.DAY, 98)


def made_up():
    return {**{c: half_hours(THURSDAY, MONDAY, coin_price) for c in fc.COINS},
            "usdt": half_hours(THURSDAY, MONDAY, lambda t: 50 + t.day + t.hour / 100)}


def by_day(points):
    return {d["day"]: d for d in rd.days_of(points)}


def test_the_rules_are_fixed():
    assert (lp.SLOPE, rd.MIN_DAYS, rd.BLOCK_WEEKS, rd.STRICT, rd.USUAL) == (0.5, 120, 2, 0.993, 0.95)
    assert (rd.FIRST_DAY, rd.LAST_DAY) == (date(2025, 10, 20), date(2026, 12, 23))
    assert rd.FROZEN_HOURS == timedelta(hours=8) and (rd.SETTLED.hour, rd.SETTLED.minute) == (20, 0)


def test_an_open_day_pairs_with_the_last_open_day_and_a_quiet_weekday_is_apart():
    found = by_day(made_up())
    assert list(found) == [SATURDAY, SUNDAY, MONDAY]
    assert [found[d]["open"] for d in found] == [True, False, True]
    assert found[SATURDAY]["previous"] == THURSDAY and found[MONDAY]["previous"] == SATURDAY
    row = found[SATURDAY]["coins"]["emami"]
    assert row["failed"] is None and row["start"]["minutesOff"] == -15 and row["end"]["minutesOff"] == -15


@pytest.mark.parametrize("change, step", [
    (lambda p: p["usdt"].update({m: 50 for m in p["usdt"] if m <= tehran(THURSDAY, 21)}), "alive"),
    (lambda p: [p["usdt"].pop(m) for m in list(p["usdt"]) if tehran(THURSDAY, 17) < m < tehran(FRIDAY, 1)], "start"),
    (lambda p: [p["usdt"].pop(m) for m in list(p["usdt"]) if tehran(SATURDAY, 5) < m < tehran(SATURDAY, 10)], "end"),
    (lambda p: p["emami"].update({tehran(SATURDAY, 8, 45): 101}), "still"),
    (lambda p: [p["emami"].pop(m) for m in list(p["emami"]) if tehran(THURSDAY, 19) < m < tehran(FRIDAY, 1)],
     "previousClose")])
def test_each_missing_input_is_counted_under_its_own_step(change, step):
    points = made_up()
    change(points)
    assert by_day(points)[SATURDAY]["coins"]["emami"]["failed"] == step


def test_the_counts_hold_no_price_relation():
    out = rd.counts(made_up())
    assert (out["openDays"], out["usableDays"], out["quietWeekdays"], out["usableQuietDays"]) == (2, 2, 1, 1)
    assert out["byCoin"]["half"]["usable"] == 2 and out["afterClosure"] == 2
    assert out["signalSpacing"]["2026-01"]["median"] == 30
    assert set(out) == {"openDays", "usableDays", "quietWeekdays", "usableQuietDays", "weeks", "afterClosure", "byMonth",
                        "byCoin", "coinsPerUsableDay", "signalSpacing", "coinSpacing"}


def test_the_power_estimate_rises_with_the_effect(monkeypatch):
    monkeypatch.setattr(rd, "SAMPLE_DRAWS", 300)
    weeks = [6] * 30
    none, strong = ([rd.sample((share, slope, weeks, seed)) for seed in range(40)]
                    for share, slope in ((0.0, 0.0), (0.5, 0.5)))
    assert sum(s for _, s, _ in none) <= 2 and sum(s for _, s, _ in strong) >= 35


def test_the_log_shows_only_a_status(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rd, "power", lambda days: [])
    lines = []
    assert rd.main({}, lines.append, lambda env: made_up()) == 0
    assert len(lines) == 1 and lines[0].startswith("record: counts sealed 0 seconds ")
