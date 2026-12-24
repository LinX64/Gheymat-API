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


def ready(points, delay=timedelta(minutes=5)):
    return {code: rd.Series(found, {m: m + delay for m in found}) for code, found in points.items()}


def by_day(points):
    return {d["day"]: d for d in rd.days_of(ready(points))}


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
    out = rd.counts(ready(made_up()))
    assert (out["openDays"], out["usableDays"], out["quietWeekdays"], out["usableQuietDays"]) == (2, 2, 1, 1)
    assert out["byCoin"]["half"]["usable"] == 2 and out["afterClosure"] == 2
    assert out["signalSpacing"]["2026-01"]["median"] == 30
    assert set(out) == {"openDays", "usableDays", "quietWeekdays", "usableQuietDays", "weeks", "afterClosure", "byMonth",
                        "byCoin", "coinsPerUsableDay", "signalSpacing", "coinsStoodStill", "endAgeMinutes"}


def test_the_power_estimate_rises_with_the_effect(monkeypatch):
    monkeypatch.setattr(rd, "SAMPLE_DRAWS", 300)
    weeks = [6] * 30
    none, strong = ([rd.sample((share, slope, weeks, seed)) for seed in range(40)]
                    for share, slope in ((0.0, 0.0), (0.5, 0.5)))
    assert sum(s for _, s, _ in none) <= 2 and sum(s for _, s, _ in strong) >= 35


def test_the_log_shows_only_a_status(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rd, "power", lambda days: [])
    lines, (opened, quiet) = [], usable_counts(ready(season(0.0)))
    monkeypatch.setattr(rd, "USABLE_OPEN", opened)
    monkeypatch.setattr(rd, "USABLE_QUIET", quiet)
    for command, days in (("count", ready(made_up())), ("rehearse", ready(season(0.0))), ("run", ready(season(0.0)))):
        assert rd.main([command], {rd.ch.OWNER_KEY: "CQ" + "A" * 41 + "="}, lines.append, lambda _, d=days: d, lambda _: Hub(0)) == 0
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
    out = rd.decide(ready(season(0.0)))
    assert out["main"]["days"] > 190 and out["verdict"]["passes"] is False


def test_a_useful_effect_passes_and_every_part_is_reported():
    out = rd.decide(ready(season(0.6, own=0.002)))
    assert out["verdict"] == {"legs": {"main": True, "withQuietDays": True, "punctual": True}, "result": "pass",
                              "passes": True}
    assert out["main"]["strict"][0] < out["main"]["usual"][0] < out["main"]["gain"]
    assert set(out["readings"]) == {"afterClosure", "ordinary", "recorded", "published", "byCoin", "slopeOne",
                                    "stampOnly", "coinsStoodStill", "coinsMoved", "withoutDips"}
    assert out["readings"]["afterClosure"]["days"] + out["readings"]["ordinary"]["days"] == out["main"]["days"]


def test_one_huge_day_cannot_carry_a_pass():
    out = rd.decide(ready(season(0.0, step=0.0005, jump=date(2026, 2, 4))))
    assert out["main"]["gain"] > 0.02
    assert out["main"]["strict"][0] <= 0 and out["verdict"]["passes"] is False


def test_a_move_above_the_limit_is_left_out_for_both():
    found = {"start": {"price": 1.0}, "end": {"price": 1.3}, "basis": 1.0, "actual": 1.01}
    assert rd.coin_errors(found, 0.5) is None
    assert rd.coin_errors({**found, "end": {"price": 1.01}, "actual": 1.3}, 0.5) is None


def test_five_coins_that_move_together_count_as_one():
    out = rd.decide(ready(season(0.6)))
    alone = out["readings"]["byCoin"]["emami"]
    assert alone["days"] == out["main"]["days"]
    for name in ("gain", "strict", "usual"):
        assert out["main"][name] == pytest.approx(alone[name], abs=1e-6)


def test_a_close_recorded_after_the_evening_is_the_basis_of_the_next_day():
    points = season(0.6, late=21)
    found = {d["day"]: d for d in rd.days_of(ready(points))}
    monday, sunday = date(2026, 1, 5), date(2026, 1, 4)
    row = found[monday]["coins"]["half"]
    assert row["failed"] is None and row["basis"] == points["half"][tehran(sunday, 23, 15)]
    assert row["basis"] != points["half"][tehran(sunday, 20, 15)]


def test_a_close_recorded_after_midnight_drops_the_coin_and_keeps_the_day():
    points = season(0.6)
    monday, sunday = date(2026, 1, 5), date(2026, 1, 4)
    for hour in range(11, 24):
        points["half"][tehran(sunday, hour, 15)] = points["half"][tehran(sunday, 0, 15)]
    found = {d["day"]: d["coins"] for d in rd.days_of(ready(points))}[monday]
    assert found["half"]["failed"] == "still" and found["emami"]["failed"] is None


def test_nothing_after_nine_changes_a_forecast():
    points, day = season(0.6), date(2026, 1, 5)
    later = {**points, "usdt": {m: p * (3 if m > tehran(day, 9) else 1) for m, p in points["usdt"].items()}}
    parts = [next(d for d in rd.days_of(ready(p)) if d["day"] == day)["coins"] for p in (points, later)]
    assert parts[0] == parts[1]


def test_too_few_days_give_no_score():
    with pytest.raises(rd.Unscored):
        rd.decide(ready(season(0.6, length=100)))


class Hub:
    def __init__(self, count):
        self.count = count

    def get(self, path, **params):
        assert params["name"] == "record-study-run"
        if self.count is None:
            raise OSError
        return self

    def json(self):
        return {"total_count": self.count}


def usable_counts(series):
    found = rd.counts(series)
    return found["usableDays"], found["usableQuietDays"]


@pytest.mark.parametrize("earlier", [1, None])
def test_an_earlier_result_or_a_failed_look_stops_before_any_reading(earlier, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def never(env):
        raise AssertionError
    lines = []
    assert rd.main(["run"], {}, lines.append, never, lambda env: Hub(earlier)) == 1
    assert "AssertionError" not in lines[0]


def test_a_day_lost_or_gained_since_the_recount_stops_unscored(monkeypatch):
    series = ready(season(0.6))
    opened, quiet = usable_counts(series)
    monkeypatch.setattr(rd, "decide", lambda found: {"scored": True})
    for expected, scored in (((opened, quiet), True), ((opened + 1, quiet), False), ((opened, quiet + 1), False)):
        monkeypatch.setattr(rd, "USABLE_OPEN", expected[0])
        monkeypatch.setattr(rd, "USABLE_QUIET", expected[1])
        if scored:
            assert rd.run(series) == {"scored": True}
        else:
            with pytest.raises(rd.Unscored):
                rd.run(series)


def test_a_dip_and_its_recovery_leave_the_side_reading():
    def one(number, signal, coin):
        found = {"failed": None, "start": {"price": 1.0}, "end": {"price": signal}, "basis": 1.0, "actual": coin}
        return {"day": number, "coins": {"emami": found}}
    days = [one(1, 1.1, 1.1), one(2, 0.9, 0.9), one(3, 1.1, 1.1), one(4, 0.9, 1.1), one(5, 1.1, 1.1)]
    assert [d["day"] for d in rd.without_dips(days)] == [1, 4, 5]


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



def test_a_point_saved_after_nine_is_not_the_end_point():
    points, day = made_up(), SATURDAY
    series = ready(points)
    late = {m: m + timedelta(minutes=5 if m <= tehran(day, 7) else 180) for m in points["usdt"]}
    series["usdt"] = rd.Series(points["usdt"], late)
    row, stamped = ({d["day"]: d for d in rd.days_of(series, only)}[day]["coins"]["emami"] for only in (False, True))
    assert row["end"]["minutesOff"] == -135 and stamped["end"]["minutesOff"] == -15
    changed = {m: p * (2 if tehran(day, 7) < m else 1) for m, p in points["usdt"].items()}
    series["usdt"] = rd.Series(changed, late)
    assert {d["day"]: d for d in rd.days_of(series)}[day]["coins"]["emami"] == row


@pytest.mark.parametrize("code, step", [("usdt", "start"), ("emami", "previousClose")])
def test_the_start_and_the_last_close_must_be_saved_by_nine_too(code, step):
    points, series = made_up(), ready(made_up())
    from_, until = tehran(THURSDAY, 17), tehran(FRIDAY, 1)
    series[code] = rd.Series(points[code], {m: tehran(SATURDAY, 9, 1) if from_ < m < until else m for m in points[code]})
    assert {d["day"]: d for d in rd.days_of(series)}[SATURDAY]["coins"]["emami"]["failed"] == step


def test_a_point_never_seen_saved_counts_only_in_the_stamp_only_reading():
    series = ready(made_up())
    series["usdt"] = rd.Series(made_up()["usdt"], {})
    assert rd.counts(series)["usableDays"] == 0 and rd.counts(series, stamp_only=True)["usableDays"] == 2


def test_evenings_without_a_coin_change_are_told_apart():
    points = made_up()
    assert by_day(points)[SATURDAY]["stoodStill"] is True
    points["half"][tehran(THURSDAY, 19, 45)] = 99
    assert by_day(points)[SATURDAY]["stoodStill"] is False


def test_the_view_of_a_day_is_the_last_publication_by_nine():
    day = date(2026, 12, 7)
    found = [(tehran(day, 8, 50), "a"), (tehran(day, 8, 59), "b"), (tehran(day, 9, 1), "c")]
    assert (tehran(day, 8, 59), "b") in rd.morning_views(found) and len(rd.morning_views(found)) == 2


def test_a_published_point_is_dated_by_the_first_view_that_holds_it():
    stamp = "2026-12-06T17:00:00Z"
    docs = {"a": {"points": []}, "b": {"points": [{"ts": stamp, "price": 5}]}, "c": {"points": [{"ts": stamp, "price": 5}]}}
    views = [(tehran(date(2026, 12, n), 8, 59), ref) for n, ref in ((6, "a"), (7, "b"), (8, "c"))]
    seen = rd.first_seen(views, lambda ref, logical: docs[ref])
    assert seen["usdt"] == {lp.moment(stamp).timestamp(): views[1][0]}


def test_saved_points_carry_the_time_of_their_first_commit():
    old, new, none = "a" * 40, "b" * 40, "0" * 40
    log = f"@20\n\n:100644 100644 {old} {new} M\tx\n@10\n\n:000000 100644 {none} {old} A\tx\n"
    assert rd.saved_record.versions(log) == {old: 10, new: 20}
    found = {"daily": {}, "points": {}, "saved": {}}
    raw = b'[{"ab": "usdt", "ps": [{"sp": 7, "ts": "2026-01-02T10:28:51Z"}]}]'
    for saved in (100, 200):
        rd.saved_record.add(found, raw, saved)
    assert list(found["saved"]["usdt"].values()) == [100]


def test_only_a_scored_run_leaves_the_mark_that_stops_the_next_one():
    text = (ROOT / ".github/workflows/record-study.yml").read_text()
    kept = text.split("- name: Keep the scored result")[1].split("- name:")[0]
    assert "if: ${{ success() && env.STEP == 'run' }}" in kept and f"name: {rd.RUN_ARTIFACT}\n" in kept
    assert "if-no-files-found: error" in kept and "actions: read\n" in text and "write" not in text
