import math
import random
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
    for command, days in (("count", made_up()), ("rehearse", season(0.0)), ("run", season(0.0))):
        assert rd.main([command], {rd.ch.OWNER_KEY: "CQ" + "A" * 41 + "="}, lines.append, lambda _, d=days: d) == 0
    assert [line.rsplit(" ", 1)[0] for line in lines] == [
        "record: count sealed 1 seconds", "record: rehearse sealed 0 seconds", "record: run sealed 1 seconds"]


def season(slope, seed=1, length=240, step=0.003, noise=0.01, own=0.0, jump=None, late=None):
    rng, level, signal = random.Random(seed), math.log(50_000), {}
    days = [rd.FIRST_DAY + timedelta(days=n) for n in range(length)]
    for day in days:
        for hour in range(24):
            level += rng.gauss(0, step) + (0.24 if (day, hour) == (jump, 2) else 0)
            signal[tehran(day, hour, 15)] = math.exp(level)
    coins, prices, last = {c: {} for c in fc.COINS}, dict.fromkeys(fc.COINS, 1_000_000.0), None
    for day in days:
        before = dict(prices)
        if day.weekday() != fc.FRIDAY:
            moved = math.log(signal[tehran(day, 8, 15)] / signal[tehran(last, 20, 15)]) if last else 0.0
            shared = rng.gauss(0, noise)
            for code in fc.COINS:
                prices[code] *= math.exp((0.5 if day == jump else slope) * moved + shared + rng.gauss(0, own))
            last = day
        for code in fc.COINS:
            opening = late if late and code == "half" else 11
            for hour in range(24):
                coins[code][tehran(day, hour, 15)] = prices[code] if hour >= opening else before[code]
    return {**coins, "usdt": signal}


def test_no_effect_fails():
    out = rd.decide(season(0.0))
    assert out["main"]["days"] > 190 and out["verdict"]["passes"] is False


def test_a_useful_effect_passes_and_every_part_is_reported():
    out = rd.decide(season(0.6, own=0.002))
    assert out["verdict"] == {"legs": {"main": True, "withQuietDays": True, "punctual": True}, "result": "pass",
                              "passes": True}
    assert out["main"]["strict"][0] < out["main"]["usual"][0] < out["main"]["gain"]
    assert set(out["readings"]) == {"afterClosure", "ordinary", "recorded", "published", "byCoin", "slopeOne"}
    assert out["readings"]["afterClosure"]["days"] + out["readings"]["ordinary"]["days"] == out["main"]["days"]


def test_one_huge_day_cannot_carry_a_pass():
    out = rd.decide(season(0.0, step=0.0005, jump=date(2026, 2, 4)))
    assert out["main"]["gain"] > 0.02
    assert out["main"]["strict"][0] <= 0 and out["verdict"]["passes"] is False


def test_a_move_above_the_limit_is_left_out_for_both():
    found = {"start": {"price": 1.0}, "end": {"price": 1.3}, "basis": 1.0, "actual": 1.01}
    assert rd.coin_errors(found, 0.5) is None
    assert rd.coin_errors({**found, "end": {"price": 1.01}, "actual": 1.3}, 0.5) is None


def test_five_coins_that_move_together_count_as_one():
    out = rd.decide(season(0.6))
    alone = out["readings"]["byCoin"]["emami"]
    assert alone["days"] == out["main"]["days"]
    for name in ("gain", "strict", "usual"):
        assert out["main"][name] == pytest.approx(alone[name], abs=1e-6)


def test_a_close_recorded_after_the_evening_is_the_basis_of_the_next_day():
    points = season(0.6, late=21)
    found = {d["day"]: d for d in rd.days_of(points)}
    monday, sunday = date(2026, 1, 5), date(2026, 1, 4)
    row = found[monday]["coins"]["half"]
    assert row["failed"] is None and row["basis"] == points["half"][tehran(sunday, 23, 15)]
    assert row["basis"] != points["half"][tehran(sunday, 20, 15)]


def test_a_close_recorded_after_midnight_drops_the_coin_and_keeps_the_day():
    points = season(0.6)
    monday, sunday = date(2026, 1, 5), date(2026, 1, 4)
    for hour in range(11, 24):
        points["half"][tehran(sunday, hour, 15)] = points["half"][tehran(sunday, 0, 15)]
    found = {d["day"]: d["coins"] for d in rd.days_of(points)}[monday]
    assert found["half"]["failed"] == "still" and found["emami"]["failed"] is None


def test_nothing_after_nine_changes_a_forecast():
    points, day = season(0.6), date(2026, 1, 5)
    later = {**points, "usdt": {m: p * (3 if m > tehran(day, 9) else 1) for m, p in points["usdt"].items()}}
    parts = [next(d for d in rd.days_of(p) if d["day"] == day)["coins"] for p in (points, later)]
    assert parts[0] == parts[1]


def test_too_few_days_give_no_score():
    assert rd.decide(season(0.6, length=100)) == {"days": rd.decide(season(0.6, length=100))["days"],
                                                  "result": "stopped: too few days"}


def part(strict, usual, gain=0.1):
    return {"strict": [strict, 1], "usual": [usual, 1], "gain": gain}


@pytest.mark.parametrize("parts, result", [
    ((part(0.1, 0.1),) * 3, "pass"), ((part(0, 0.1), part(0.1, 0.1), part(0.1, 0.1)), "fail"),
    ((part(0.1, 0.1), part(0.1, 0), part(0.1, 0.1)), "fail: not robust"),
    ((part(0.1, 0.1), part(0.1, 0.1), part(0.1, 0.1, -0.1)), "fail: not robust"),
    ((part(0.1, 0.1), part(0.1, 0.1), {"days": 0, "gain": None}), "fail: not robust")])
def test_a_pass_needs_all_three(parts, result):
    out = rd.verdict(*parts)
    assert out["result"] == result and out["passes"] is (result == "pass")


def test_the_study_is_off_until_the_rules_are_checked():
    assert 'STEP: "off"' in (ROOT / ".github/workflows/record-study.yml").read_text()
