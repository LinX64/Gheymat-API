import json
import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import next_day_range as nd

fc = nd.fc


def made_up(storms, days=1500, seed=2, codes=("emami", "azadi", "usd", "eur"), still=0.0):
    rng, first = random.Random(seed), nd.HISTORY_END - timedelta(days=days)
    out, prices, size = {c: {} for c in codes}, dict.fromkeys(codes, 1e6), 0.01
    for i in range(days + 1):
        day = first + timedelta(days=i)
        if storms:
            size = min(max(size * math.exp(rng.gauss(0, 0.25)), 0.002), 0.05)
        for code in codes:
            if day.weekday() != fc.FRIDAY and (code != "usd" or rng.random() >= still):
                prices[code] *= math.exp(rng.gauss(0, size))
            out[code][day.isoformat()] = [None, prices[code]]
    return out


@pytest.fixture(autouse=True)
def fewer_draws(monkeypatch):
    monkeypatch.setattr(nd, "DRAWS", 400)


def test_open_days_follow_the_coin_market():
    thursday, friday, saturday, sunday = (date(2026, 12, d) for d in (10, 11, 12, 13))
    closes = {"emami": {thursday: 1.0, friday: 2.0, saturday: 2.0, sunday: 3.0},
              "azadi": {thursday: 1.0, friday: 1.0, saturday: 1.0, sunday: 1.0},
              "usd": {thursday: 1.0, friday: 2.0, saturday: 3.0, sunday: 4.0}}
    assert nd.open_days(closes) == [thursday, sunday]


def test_a_move_must_end_on_the_next_open_day():
    days = [date(2026, 12, d) for d in (12, 13, 14, 15)]
    series = fc.Series([(days[0], 1.0), (days[2], 2.0), (days[3], 4.0)])
    assert [(a, b) for a, b, _, _ in nd.next_day_returns(series, days, set())] == [(days[2], days[3])]


def test_nothing_after_the_basis_day_changes_a_range():
    codes, day = made_up(True), date(2026, 11, 25)
    closes = nd.closes_of(codes)
    days = nd.open_days(closes)

    def ranges(prices):
        rows = nd.code_rows(("usd", prices, days))["rows"]
        return [(r["bands"], r["state"], r["still"]) for r in rows if r["day"] <= days[days.index(day) + 1]]

    before = ranges(closes["usd"])
    later = {d: p * (1.4 if d > day else 1) for d, p in closes["usd"].items()}
    assert ranges(later) == before
    changed = {d: p * (1.05 if d == day else 1) for d, p in closes["usd"].items()}
    assert ranges(changed)[-1] != before[-1] and ranges(changed)[:-2] == before[:-2]


def test_a_price_that_repeats_too_often_gets_no_range():
    codes = made_up(False, still=0.3)
    closes = nd.closes_of(codes)
    found = {c: nd.code_rows((c, closes[c], nd.open_days(closes))) for c in ("usd", "eur")}
    assert not found["usd"]["rows"] and found["usd"]["heldBack"] > 500
    assert found["eur"]["rows"] and not found["eur"]["heldBack"]


def test_a_wrong_unit_changes_no_range_but_its_own_days():
    closes = nd.closes_of(made_up(False))
    days = nd.open_days(closes)
    wrong = {d: p * (10 if days[-200] <= d < days[-196] else 1) for d, p in closes["usd"].items()}
    clean, repaired = nd.code_rows(("usd", closes["usd"], days)), nd.code_rows(("usd", wrong, days))
    assert repaired["wrongUnit"] == 2 and not repaired["heldBack"]
    ranges = {r["day"]: r["bands"]["follows"] for r in repaired["rows"]}
    expected = {r["day"]: r["bands"]["follows"] for r in clean["rows"]}
    assert set(expected) - set(ranges) == {days[-200], days[-196]}
    assert all(found == expected[day] for day, found in ranges.items() if day < days[-200])
    assert all(found == pytest.approx(expected[day], rel=0.15) for day, found in ranges.items() if day > days[-196])


def test_a_lasting_change_of_unit_is_one_repair():
    closes = nd.closes_of(made_up(False))
    days = nd.open_days(closes)
    moved = {d: p * (10 if d >= days[-200] else 1) for d, p in closes["usd"].items()}
    assert nd.code_rows(("usd", moved, days))["wrongUnit"] == 1


def test_the_day_is_the_unit():
    bands = {name: (-0.1, 0.1) for name in nd.NAMES}
    first, second = date(2026, 12, 12), date(2026, 12, 13)
    rows = [{"day": first, "moved": 0.0, "bands": bands}, {"day": first, "moved": 0.2, "bands": bands},
            {"day": second, "moved": 0.0, "bands": bands}]
    assert [values[1] for values in nd.day_means(rows).values()] == [0.5, 1.0]


def part(low, gain, coverage):
    return {"follows": {"interval995": [low, 1], "gain": gain, "coverage": coverage, "coverageMoving": coverage}}


@pytest.mark.parametrize("earlier, recent, whole, passes", [
    (part(0.01, 1, 0), part(0, 0.01, 0.76), part(0, 0, 0.79), True),
    (part(0.0, 1, 0), part(0, 0.01, 0.76), part(0, 0, 0.79), False),
    (part(0.01, 1, 0), part(0, 0.0, 0.76), part(0, 0, 0.79), False),
    (part(0.01, 1, 0), part(0, 0.01, 0.74), part(0, 0, 0.79), False),
    (part(0.01, 1, 0), part(0, 0.01, 0.76), part(0, 0, 0.83), False),
])
def test_the_verdict_needs_every_condition(earlier, recent, whole, passes):
    assert nd.verdict(earlier, recent, whole)["passes"] is passes


def test_storms_are_found_and_calm_noise_is_not():
    stormy, plain = nd.study(made_up(True)), nd.study(made_up(False))
    assert stormy["earlier"]["follows"]["interval995"][0] > 0
    assert stormy["stateSizes"]["earlier"]["codesRising"] == 4
    assert plain["earlier"]["follows"]["gain"] < 0.01 and not plain["verdict"]["passes"]
    assert 0.75 < plain["whole"]["fixed"]["coverage"] < 0.85
    assert stormy["recent"]["weeks"] == nd.LAST_WEEKS


def test_the_log_shows_only_a_status(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source, lines = tmp_path / "in.json", []
    source.write_text("[]")
    key = "CQ" + "A" * 41 + "="
    assert nd.main(["run", str(source)], {nd.OWNER_KEY: key}, lines.append) == 1
    assert lines[0].startswith("study: failed (") and lines[1].startswith("study: run sealed 1 seconds ")
    assert (tmp_path / ".study-out/run/owner/result.bin").is_file()
    assert json.loads(source.read_text()) == []


def test_the_study_is_off_and_seals_to_the_owner_only():
    text = (ROOT / ".github/workflows/range-study.yml").read_text()
    assert 'STEP: "off"' in text and "STUDY_PUBKEY" not in text
