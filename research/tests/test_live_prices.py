import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import live_prices as lp

lr, nd, fc = lp.lr, lp.nd, lp.fc
THURSDAY, FRIDAY, SATURDAY, SUNDAY = (date(2026, 12, d) for d in (24, 25, 26, 27))
KEY = (b"k" * 32,)


def tehran(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=lr.TEHRAN)


def utc(local):
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def coins(prices):
    return {c: {d.isoformat(): [None, p] for d, p in prices.items()} for c in fc.COINS}


def published(*points):
    return {"points": [{"ts": utc(moment), "price": price} for moment, price in points]}


def found(*points):
    return {"usdt": [[utc(moment), price, None] for moment, price in points]}


CODES = coins({THURSDAY - timedelta(days=1): 90, THURSDAY: 100, FRIDAY: 100})
EVENING = published((tehran(THURSDAY, 20, 31), 50.0))
MORNING = found((tehran(SATURDAY, 7, 59), 51.0), (tehran(SATURDAY, 8, 59), 52.0), (tehran(SATURDAY, 9, 1), 99.0))


def made(codes=CODES, evening=EVENING, morning=MORNING, now=None):
    return lp.forecast(codes, {}, evening, morning, now or tehran(SATURDAY, 9, 5))


def test_the_rules_are_fixed_before_the_first_day():
    assert (lp.SLOPE, lp.LOOKS, lp.FIRST_DAY) == (0.5, (24, 48), date(2026, 12, 26))
    assert (lp.CLOSE.hour, lp.CLOSE.minute, lp.CUTOFF.hour, lp.RUN_UNTIL.hour) == (20, 30, 9, 17)
    assert lp.MAX_AGE == timedelta(hours=3) and lp.MAX_MOVE == 0.25


def test_the_forecast_spans_the_closure_and_stops_at_nine():
    doc = made()
    row = doc["codes"]["emami"]
    assert (doc["day"], doc["basis"], row["last"]) == ("2026-12-26", "2026-12-24", "2026-12-24")
    assert row["noChange"] == 100 and row["forecast"] == pytest.approx(100 * math.sqrt(52 / 50))
    assert (row["start"]["from"], row["start"]["minutesOff"]) == ("published", 1)
    assert (row["end"]["from"], row["end"]["minutesOff"]) == ("source", -1)
    later = found((tehran(SATURDAY, 7, 59), 51.0), (tehran(SATURDAY, 8, 59), 52.0), (tehran(SATURDAY, 9, 1), 5.0))
    assert made(morning=later)["codes"] == doc["codes"]


def test_a_coin_that_moved_on_the_closed_day_starts_there():
    evening = published((tehran(THURSDAY, 20, 31), 50.0), (tehran(FRIDAY, 20, 31), 51.0))
    codes = {**CODES, "half": {**CODES["half"], FRIDAY.isoformat(): [None, 110]}}
    out = made(codes, evening)["codes"]
    assert (out["half"]["last"], out["half"]["noChange"], out["half"]["start"]["price"]) == ("2026-12-25", 110, 51.0)
    assert out["emami"]["last"] == "2026-12-24"


def test_old_points_give_no_forecast_but_the_points_are_kept():
    stale = made(evening=published((tehran(THURSDAY, 17, 0), 50.0)))
    assert stale["codes"] == {} and stale["points"] == MORNING
    assert made(morning=found((tehran(SATURDAY, 5, 0), 51.0)))["codes"] == {}


@pytest.mark.parametrize("now, valid", [
    (tehran(SATURDAY, 8, 59), False), (tehran(SATURDAY, 9, 0), True), (tehran(SATURDAY, 16, 59), True),
    (tehran(SATURDAY, 17, 0), False), (tehran(FRIDAY, 12), False)])
def test_a_run_counts_only_in_its_window(now, valid):
    assert lp.allowed(now.astimezone(timezone.utc)) is valid


def stored(doc, moment, name="x"):
    return {**doc, "stored": utc(moment), "sha256": name}


OPEN = coins({THURSDAY: 100, FRIDAY: 100, SATURDAY: 104})


def test_the_first_file_of_a_day_is_scored_on_the_published_close():
    first, second = stored(made(), tehran(SATURDAY, 9, 6)), stored({**made(), "codes": {}}, tehran(SATURDAY, 10), "y")
    out = lp.sort_days([second, first], OPEN)
    assert out["scored"]["2026-12-26"] == pytest.approx((math.log(1.04), math.log(1.04) / 2))
    assert out["missed"] == []


def test_each_day_lands_in_one_place():
    doc, soon = made(), tehran(SATURDAY, 9, 6)
    for codes, given, moment, name in (
            (CODES, doc, soon, "waiting"), (coins({THURSDAY: 100, SATURDAY: 100, SUNDAY: 101}), doc, soon, "closed"),
            (OPEN, doc, tehran(SATURDAY, 17, 11), "late"), (OPEN, {**doc, "codes": {}}, soon, "noSignal"),
            (OPEN, {**doc, "basis": "2026-12-23"}, soon, "wrongBasis")):
        out = lp.sort_days([stored(given, moment)], codes)
        assert out[name] == ["2026-12-26"] and out["scored"] == {}
    assert lp.sort_days([], OPEN)["missed"] == ["2026-12-26"]


def run_of(count):
    days, day = [], SATURDAY
    while len(days) < count:
        if day.weekday() != fc.FRIDAY:
            days.append(day)
        day += timedelta(days=1)
    prices = {THURSDAY: 100.0} | {d: 100.0 + 2 * (n % 2 == 0) for n, d in enumerate(days)}
    record, before = [], THURSDAY
    for day in days:
        row = {"noChange": prices[before], "forecast": (prices[before] + prices[day]) / 2}
        record.append(stored({"day": day.isoformat(), "basis": before.isoformat(), "codes": {"emami": row}},
                             tehran(day, 9, 6), day.isoformat()))
        before = day
    return record, coins(prices)


@pytest.mark.parametrize("count, looks", [(23, []), (24, ["24"]), (47, ["24"]), (48, ["24", "48"])])
def test_no_error_is_shown_before_a_fixed_look(count, looks):
    record, codes = run_of(count)
    out = lp.score(record, codes, [])
    assert out["scored"] == count and list(out["looks"]) == looks
    assert not {"gain", "interval95"} & set(out)


def test_a_look_does_not_move_as_days_are_added():
    (short, codes), (longer, more) = run_of(24), run_of(30)
    assert lp.score(short, codes, [])["looks"]["24"] == lp.score(longer, more, [])["looks"]["24"]
    assert lp.score(short, codes, [])["looks"]["24"]["gain"] == pytest.approx(0.5, abs=0.02)


def test_source_rows_keep_their_stamps_and_only_the_needed_codes():
    rows = [{"ab": "usdt", "ps": [{"sp": 5, "ts": "2026-12-20T05:00:00Z"}, {"sp": 4, "ts": "2026-12-20T04:00:00Z"},
                                  {"sp": 4, "ts": "bad"}]}, {"ab": "sek", "ps": []}, None]
    assert lp.source_points(rows) == {"usdt": [["2026-12-20T04:00:00Z", 4, None], ["2026-12-20T05:00:00Z", 5, None]]}


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lp.lr, "GitHub", lambda env: None)
    monkeypatch.setattr(lp, "read_inputs", lambda hub: (CODES, {}, EVENING))
    monkeypatch.setattr(lp.headline_log, "state_keys", lambda env, info: KEY)
    monkeypatch.setattr(lp, "source_points", lambda rows: MORNING)

    def start(record, now, checked=True, fetch=lambda session: []):
        monkeypatch.setattr(lp.lr, "earlier_record", lambda *_: (record, [], False))
        lines = []
        assert lp.live({}, lines.append, now, checked, fetch) == 0
        return lines, tmp_path / ".live-out/prices.bin"
    return start


def test_a_valid_run_seals_forecast_and_points_and_carries_the_record(job):
    lines, file = job([], tehran(SATURDAY, 9, 5))
    raw = file.read_bytes()
    docs, _ = lr.unpacked(raw, utc(tehran(SATURDAY, 9, 6)), KEY)
    assert docs[0]["points"] == MORNING and len(docs[0]["codes"]) == 5
    assert lines[1] == f"prices: sealed sha256 {docs[0]['sha256']}"
    again = lr.packed({**made(), "day": "2026-12-27"}, docs, [], KEY, "day")
    assert [d["day"] for d in lr.unpacked(again, "z", KEY)[0]] == ["2026-12-26", "2026-12-27"]


def test_nothing_is_read_or_sealed_outside_the_window_or_twice(job):
    def never(session):
        raise AssertionError
    for record, now in (([], tehran(SATURDAY, 17, 1)), ([], tehran(THURSDAY, 12)),
                        ([stored(made(), tehran(SATURDAY, 9, 6))], tehran(SATURDAY, 11))):
        lines, file = job(record, now, fetch=never)
        assert not file.exists() and not any("sha256" in line for line in lines)


def test_the_rehearsal_seals_nothing(job):
    lines, file = job([], tehran(THURSDAY, 15), checked=False)
    assert lines[-1].startswith("prices: rehearsal done") and not file.parent.exists()


def test_the_job_is_started_by_hand_and_shares_nothing_with_publishing():
    text = (ROOT / ".github/workflows/price-live.yml").read_text()
    assert "schedule" not in text and "actions/cache" not in text and "push:" not in text and "write" not in text
    assert "group: price-live\n" in text and "timeout-minutes: 5\n" in text
    assert "STATE_KEY" not in text and "SIGNING_KEY" not in text
