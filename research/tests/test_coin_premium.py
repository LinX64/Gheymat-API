import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import closed_hours as ch
import coin_premium as cp

END = ch.HISTORY_END


def made_up(pull, days=1300, seed=5):
    rng = random.Random(seed)
    first = END - timedelta(days=days)
    start = int(ch.at(first - timedelta(days=3), (0, 0))) // ch.HOUR * ch.HOUR
    level, candles = math.log(2000), []
    for i in range((days + 5) * 24):
        level += rng.gauss(0, 0.001)
        candles.append((start + i * ch.HOUR, math.exp(level)))
    world, codes = ch.World(candles), {c: {} for c in (*cp.PURE_GRAMS, cp.DOLLAR)}
    dollar, gaps = math.log(100_000), dict.fromkeys(cp.PURE_GRAMS, 0.0)
    held: dict = {}
    for i in range(days + 1):
        day, yesterday = first + timedelta(days=i), dollar
        if day.weekday() != ch.fc.FRIDAY:
            dollar += rng.gauss(0, 0.002)
            for code, grams in cp.PURE_GRAMS.items():
                gaps[code] = gaps[code] * (1 - pull) + rng.gauss(0, 0.01)
                gold = math.log(grams * world.price(ch.at(day, ch.COIN_CLOSE)) / cp.OUNCE_GRAMS)
                held[code] = round(math.exp(gold + yesterday + gaps[code] + 0.1))
        for code, price in held.items():
            codes[code][day.isoformat()] = [None, price]
        codes[cp.DOLLAR][day.isoformat()] = [None, math.exp(dollar)]
    return {"codes": codes, "world": candles, "live": {}}


@pytest.fixture(scope="module")
def pulled():
    return made_up(0.3)


def test_the_premium_uses_the_dollar_of_the_day_before():
    day = date(2026, 6, 3)
    dollar = cp.fc.Series([(day - cp.DAY, 100_000.0), (day, 999_999.0)])
    world = ch.World([(ch.at(day, ch.COIN_CLOSE) - ch.HOUR, cp.OUNCE_GRAMS), (ch.at(day, ch.COIN_CLOSE), 9e9)])
    found = cp.premiums("half", {day: 3.6612 * 100_000 * 1.1}, dollar, [day], world)
    assert found == {day: pytest.approx(math.log(1.1))}


def test_the_usual_level_is_the_average_of_the_days_before():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(cp.USUAL_DAYS + 1)]
    found = dict.fromkeys(days, 0.1) | {days[-1]: 0.25}
    assert cp.pulls(found) == {days[-1]: pytest.approx(-0.15)}


def test_the_strength_waits_shrinks_pools_and_never_pushes_away():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(cp.BURN_IN + 1)]
    pairs = [{"known": d, "world": 0.1, "local": 0.05} for d in days for _ in range(5)]
    found = cp.Strength(pairs)
    assert found.known_at(days[cp.BURN_IN - 2]) is None
    assert found.known_at(days[cp.BURN_IN - 1]) == pytest.approx(0.5 * cp.BURN_IN / (cp.BURN_IN + cp.SHRINK))
    assert cp.Strength([{**p, "local": -0.05} for p in pairs]).known_at(days[-1]) == 0.0


def test_a_week_starts_from_wednesday_or_the_open_day_before_it():
    sessions = [date(2026, 12, d) for d in (12, 13, 14, 16, 17, 19, 21, 22, 24)]
    assert cp.week_days(sessions) == {date(2026, 12, 12): date(2026, 12, 16), date(2026, 12, 19): date(2026, 12, 22)}


PRIMARY = ("nextDay", "nextDayWithRepeatedDays", "weekly")
SETTLED = ("nextDaySettled", "weeklySettled")


def picked(data, day, names=PRIMARY):
    made = cp.forecasts(data)
    return [[(r["code"], r["basis"], r["beta"], r["world"], r["bands"]) for r in made[name] if r["last"] == day]
            for name in names]


def test_nothing_after_the_close_changes_a_forecast(pulled):
    day = date(2026, 11, 25)
    close, before = ch.at(day, ch.COIN_CLOSE), picked(pulled, day, PRIMARY + SETTLED)
    assert all(len(rows) >= 5 for rows in before)
    later = {**pulled, "world": [(t, p * 1.3 if t + ch.HOUR > close else p) for t, p in pulled["world"]],
             "codes": {c: {d: [None, v[1] * (1.1 if d > day.isoformat() or c == cp.DOLLAR and d == day.isoformat()
                                             else 1)] for d, v in s.items()} for c, s in pulled["codes"].items()}}
    assert picked(later, day, PRIMARY + SETTLED) == before
    last = {**pulled, "world": [(t, p * 1.01 if close - ch.HOUR < t + ch.HOUR <= close else p)
                                for t, p in pulled["world"]]}
    assert all(a != b for a, b in zip(picked(last, day), before))
    eve = (day - cp.DAY).isoformat()
    dollar = {d: [None, v[1] * (1.05 if d == eve else 1)] for d, v in pulled["codes"][cp.DOLLAR].items()}
    changed = picked({**pulled, "codes": {**pulled["codes"], cp.DOLLAR: dollar}}, day, SETTLED)
    assert all(a != b for a, b in zip(changed, before[len(PRIMARY):]))


def test_the_settled_reading_is_one_open_day_older():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(cp.USUAL_DAYS + 2)]
    found = dict.fromkeys(days, 0.1) | {days[-2]: 0.25}
    assert cp.settled_pulls(found) == {days[-1]: pytest.approx(-0.15)}


def result(strict, low, recent, refs=("noChange",)):
    return {"earlier": {"gains": {f"middleVs{r}": {"strictLow": strict, "low": low} for r in refs}},
            "recent": {"gains": {f"middleVs{r}": {"gain": recent} for r in refs}}}


def test_the_verdict_needs_the_strict_interval_and_the_recent_weeks():
    assert cp.verdict(result(0.01, 0.02, 0.01), ("noChange",))
    assert not cp.verdict(result(0.0, 0.02, 0.01), ("noChange",))
    assert not cp.verdict(result(0.01, 0.02, 0.0), ("noChange",))
    mixed = result(0.01, 0.02, 0.01, ("default", "noChange"))
    mixed["earlier"]["gains"]["middleVsdefault"]["strictLow"] = -0.01
    assert not cp.verdict(mixed, ("default", "noChange"))


def test_a_planted_return_is_found_and_the_rest_is_reported(pulled):
    out = cp.study(pulled)
    assert out["nextDay"]["passes"] is True
    assert set(out["nextDay"]["byCode"]) == set(cp.PURE_GRAMS)
    assert out["weekly"]["recent"]["weeks"] == ch.RECENT_WEEKS
    assert set(out["weekly"]["earlier"]["gains"]) == {"middleVsdefault", "rangeVsdefault", "middleVsnoChange",
                                                      "rangeVsnoChange"}


def test_no_return_does_not_pass():
    assert cp.study(made_up(0.0, seed=9))["nextDay"]["passes"] is False


def test_the_workflow_is_off_and_seals_to_the_owner_only():
    text = (ROOT / ".github/workflows/coin-study.yml").read_text()
    assert 'REHEARSE: "off"' in text and 'RUN: "off"' in text
    assert "STUDY_PUBKEY" not in text
