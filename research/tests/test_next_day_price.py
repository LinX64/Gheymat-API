import json
import math
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import closed_hours as ch
import next_day_price as nd
import saved_record

fc = ch.fc
NOON = datetime(2026, 12, 24, 12, tzinfo=timezone.utc).timestamp()
OPENING = (9, 0)
RECORD_FROM, RECORD_TO = date(2025, 10, 20), date(2026, 7, 4)


def candles_for(seed):
    rng, level, out = random.Random(seed), math.log(50_000), []
    for start in range(int(nd.START.timestamp()), int(NOON) - ch.HOUR, ch.HOUR):
        level += rng.gauss(0, 0.003)
        out.append((start, math.exp(level)))
    return out


def days_between(first, last):
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def made_up(strength, seed=1, opening=OPENING):
    rng, candles = random.Random(seed), candles_for(seed)
    tether, price, last = nd.finished(candles), 1_000_000.0, None
    codes = {code: {} for code in (*fc.COINS, "usd")}
    for day in days_between(nd.FIRST_DAY, ch.HISTORY_END):
        if day.weekday() != fc.FRIDAY:
            moved = tether.move(ch.at(last, ch.COIN_CLOSE), ch.at(day, opening)) if last else 0.0
            price *= math.exp(strength * moved + rng.gauss(0, 0.004))
            last = day
        for code in codes:
            codes[code][day.isoformat()] = [None, round(price)]
    points = {code: {} for code in fc.COINS}
    for day in days_between(RECORD_FROM, RECORD_TO):
        before, now = (codes["emami"][d.isoformat()][1] for d in (day - nd.DAY, day))
        for half in range(48):
            for code in fc.COINS:
                points[code][ch.at(day, (0, 0)) + half * 1800] = before if half < 2 * opening[0] else now
    points["usdt"] = {moment: value for moment, value in zip(tether.times, tether.prices)
                      if ch.at(RECORD_FROM, (0, 0)) <= moment <= ch.at(RECORD_TO, (0, 0))}
    daily = {d.isoformat(): tether.nearest(ch.at(d, nd.DAILY_TIME)) for d in days_between(nd.FIRST_DAY, RECORD_TO)}
    live = {code: [(ch.at(d, (hour, 0)), codes[code][d.isoformat()][1])
                   for d in days_between(ch.LIVE_SINCE, ch.HISTORY_END) for hour in (12, 21)] for code in codes}
    live |= {"usdt": [], "gram": live["emami"]}
    codes["gram"] = {d: v for d, v in codes["emami"].items() if d >= "2026-11-09"}
    gram = {d: v[1] for d, v in codes["emami"].items() if d <= RECORD_TO.isoformat()}
    record = {"daily": {"usdt": daily, "gram": gram}, "points": points}
    return {"feed": {"codes": codes, "live": live}, "record": record, "candles": candles}


def ready(made):
    return nd.prepare(made["feed"], made["record"]) | {"candles": made["candles"], "gold": candles_for(99)}


@pytest.fixture(scope="module")
def strong():
    return made_up(0.8)


@pytest.fixture(scope="module")
def result(strong):
    return nd.decide(ready(strong), lambda _: None)


def test_the_rules_are_fixed():
    assert (nd.FIRST_DAY, nd.HELD_OUT_FROM, ch.HISTORY_END) == (date(2022, 12, 1), date(2025, 12, 27), date(2026, 12, 23))
    assert (nd.CLOSE, nd.EARLIEST, nd.LATEST, nd.DAILY_TIME) == ((20, 30), (3, 30), (11, 0), (23, 30))
    assert (nd.DAILY_GAP, nd.DAILY_SHARE, nd.DAILY_CORRELATION) == (0.015, 0.90, 0.80)
    assert (nd.YEAR_SHARE, nd.YEAR_DAYS) == (0.85, 100)
    assert (nd.NIGHT_GAP, nd.NIGHT_SHARE, nd.NIGHT_CORRELATION) == (0.010, 0.85, 0.70)
    assert (nd.MAX_FLAT, nd.MAX_MISSING, nd.MIN_SAME_CLOSE) == (0.20, 0.10, 0.90)
    assert (nd.MIN_CHANGE_DAYS, nd.CHANGE_TAIL, nd.MAX_AGE, nd.MAX_STEP) == (100, 0.05, 3 * 3600, 90 * 60)
    assert (nd.BURN_IN, nd.SHRINK, nd.MAX_MOVE, nd.DRAWS, ch.BLOCK_WEEKS) == (60, 60, 0.25, 10_000, 4)
    assert (nd.STRICT, nd.USUAL, nd.MIN_EARLIER, nd.MIN_HELD_OUT) == (0.992, 0.95, 500, 120)
    assert (nd.RANGE_ERRORS, nd.RANGE_SHARE) == (250, 0.80) and nd.PAUSE >= 2


def test_a_price_counts_only_once_its_hour_has_ended_and_for_three_hours():
    points = nd.finished([(0, 10.0), (3600, 11.0)])
    assert points.price(7199) == 10.0 and points.price(7200) == 11.0
    assert points.price(7200 + 3 * 3600) == 11.0 and points.price(7201 + 3 * 3600) is None
    assert points.nearest(3000) == 10.0 and points.nearest(3600 - 3 * 3600 - 1) is None


def test_the_forecast_time_is_the_early_edge_of_the_first_changes(strong):
    data = ready(strong)
    found = nd.settle_time(data["recorded"], data["sessions"])
    assert found["time"] == OPENING and found["days"] >= 200 and found["movedBefore"] == 0
    assert nd.settle_time(data["recorded"], data["sessions"][-100:])["time"] == nd.EARLIEST


@pytest.mark.parametrize("opening, expected", [((1, 0), (3, 30)), ((15, 0), (11, 0))])
def test_the_forecast_time_stays_inside_its_limits(opening, expected):
    data = ready(made_up(0.0, opening=opening))
    assert nd.settle_time(data["recorded"], data["sessions"])["time"] == expected


def test_a_change_after_a_gap_in_the_record_is_not_used():
    day = date(2026, 1, 5)
    before = [(ch.at(day, (0, 0)) - 600, 1.0)]
    late = {"emami": {day - nd.DAY: before, day: [(ch.at(day, (9, 0)), 2.0)]}}
    assert nd.first_change(late, day) is None
    late["emami"][day].insert(0, (ch.at(day, (8, 0)), 1.0))
    assert nd.first_change(late, day) == 540


def test_the_slope_counts_days_uses_earlier_days_and_is_never_negative():
    days = [date(2024, 1, 1) + timedelta(days=n) for n in range(80)]
    pairs = [{"day": d, "world": 0.01, "local": 0.01} for d in days for _ in range(5)]
    slope = nd.Slope(pairs)
    assert slope.before(days[59]) is None and slope.before(days[60]) == pytest.approx(0.5)
    pairs[70 * 5]["local"] = 0.2
    changed = nd.Slope(pairs)
    assert changed.before(days[70]) == slope.before(days[70]) and changed.before(days[71]) != slope.before(days[71])
    assert nd.Slope([{**p, "local": -0.01} for p in pairs]).before(days[79]) == 0.0


def forecast(made, day, moment=OPENING):
    data = ready(made)
    coins = {c: data["closes"][c] for c in fc.COINS}
    rows = nd.rows_of(nd.pairs_of(coins, data["sessions"], nd.finished(made["candles"]), moment))
    return [(r["code"], r["basis"], r["b"], r["shift"]) for r in rows if r["day"] == day]


def test_nothing_after_the_forecast_time_changes_a_forecast(strong):
    day = date(2026, 11, 28)
    limit = ch.at(day, OPENING)
    late = {"candles": [(t, p * 1.3 if t + ch.HOUR > limit else p) for t, p in strong["candles"]],
            "record": strong["record"],
            "feed": {"codes": {c: {d: [None, v[1] * (1.1 if d >= day.isoformat() else 1)] for d, v in s.items()}
                               for c, s in strong["feed"]["codes"].items()},
                     "live": {c: [(t, p * 1.1 if t >= limit else p) for t, p in s]
                              for c, s in strong["feed"]["live"].items()}}}
    before = forecast(strong, day)
    assert len(before) == 5 and forecast(late, day) == before
    last = {**strong, "candles": [(t, p * 1.01 if limit - 1800 == t + ch.HOUR else p) for t, p in strong["candles"]]}
    assert forecast(last, day) != before
    assert forecast(strong, day, nd.EARLIEST) != before


def test_the_error_is_the_mean_over_coins_and_the_gain_a_ratio_of_sums():
    first, second = date(2026, 1, 3), date(2026, 1, 4)
    rows = [{"day": first, "local": 0.02, "shift": 0.01, "b": 1, "code": "x"},
            {"day": first, "local": -0.04, "shift": 0.0, "b": 1, "code": "y"},
            {"day": second, "local": 0.01, "shift": 0.01, "b": 1, "code": "x"}]
    out = nd.score(rows)
    assert out["days"] == 2 and out["gain"] == pytest.approx(1 - 0.025 / 0.04)


def test_the_blocks_meet_at_the_fixed_date():
    rows = [{"day": date(2025, 12, 26)}, {"day": date(2025, 12, 27)}]
    assert nd.blocks(rows) == ([rows[0]], [rows[1]])


def test_a_planted_effect_passes(result):
    assert all(check["ok"] for check in result["checks"].values())
    assert result["header"]["time"]["time"] == OPENING
    assert result["verdict"]["passes"] is True and result["verdict"]["result"] == "pass"
    assert result["blocks"]["earlier"]["days"] > 800 and result["blocks"]["heldOut"]["days"] > 290
    assert result["blocks"]["heldOut"]["last"] == "2026-12-23"


def test_every_reading_is_present(result):
    found = result["readings"]
    assert set(found) == {"reopening", "ordinary", "sincePublished", "byCoin", "dollar", "gram", "gold", "slopeOne",
                          "earliestTime", "ownSignal", "range", "leftOut"}
    assert found["earliestTime"]["heldOut"]["gain"] < result["blocks"]["heldOut"]["gain"]
    assert found["ownSignal"]["agreement"]["correlation"] == pytest.approx(1)
    assert found["reopening"]["heldOut"]["days"] + found["ordinary"]["heldOut"]["days"] == result["blocks"]["heldOut"]["days"]
    assert 0.7 < found["range"]["inside"] / found["range"]["coinDays"] < 0.9
    assert found["gram"]["heldOut"]["days"] > 100 and found["dollar"]["earlier"]["days"] > 800


def test_no_effect_does_not_pass():
    assert nd.decide(ready(made_up(0.0, seed=5)), lambda _: None)["verdict"]["passes"] is False


def test_the_verdict_needs_all_three():
    def part(strict, usual):
        return {"interval992": [strict, 1], "interval95": [usual, 1]}
    good, bad = part(0.01, 0.01), part(-0.01, 0.01)
    assert nd.verdict(good, good, good)["result"] == "pass"
    assert nd.verdict(bad, good, good)["result"] == "fail" and nd.verdict(good, bad, good)["result"] == "pass"
    assert nd.verdict(good, part(0.01, -0.01), good)["result"] == "fail"
    shaky = nd.verdict(good, good, part(0.01, -0.01))
    assert shaky["result"] == "fail: not robust" and shaky["passes"] is False


@pytest.mark.parametrize("break_it, name", [
    (lambda m: m["record"]["daily"].update(usdt={d: 100.0 for d in m["record"]["daily"]["usdt"]}), "a"),
    (lambda m: m["record"]["points"].update(usdt={t: 100.0 for t in m["record"]["points"]["usdt"]}), "c"),
    (lambda m: m.update(candles=[(t, 5.0) for t, _ in m["candles"]]), "d"),
    (lambda m: m.update(candles=[row for i, row in enumerate(m["candles"]) if i % 60 < 24]), "e"),
    (lambda m: m["record"]["points"].update(emami={t: 7.0 for t in m["record"]["points"]["emami"]},
                                            azadi={t: 7.0 for t in m["record"]["points"]["azadi"]}), "f")])
def test_a_missed_limit_stops_before_any_score(strong, break_it, name):
    made = {**strong, "record": {part: dict(strong["record"][part]) for part in ("daily", "points")}}
    break_it(made)
    lines = []
    out = nd.decide(ready(made), lines.append)
    assert out["checks"][name]["ok"] is False and out["result"].startswith("stopped")
    assert not {"blocks", "verdict", "readings", "repeatedDays"} & set(out) and lines == []


def test_candles_that_end_too_early_stop_the_study(strong):
    out = nd.decide(ready({**strong, "candles": strong["candles"][:-48]}), lambda _: None)
    assert out["reachesLastDay"] is False and "blocks" not in out


def test_the_close_since_publishing_is_the_published_one():
    prices = {date(2026, 11, 11): 1.0, date(2026, 11, 14): 2.0, date(2026, 11, 15): 3.0}
    assert nd.final_closes(prices, {date(2026, 11, 14): 2.5}) == {date(2026, 11, 11): 1.0, date(2026, 11, 14): 2.5}


class Http:
    def __init__(self, fail=0, status=200, shift=0):
        self.calls, self.fail, self.status, self.shift = [], fail, status, shift

    def get(self, url, params, **_):
        self.calls.append(params)
        reply = self

        class Reply:
            status_code = 500 if len(reply.calls) <= reply.fail else reply.status

            def json(self):
                starts = range(params["from"], params["to"] + 1, ch.HOUR)
                return {"s": "ok", "t": [t + reply.shift for t in starts], "c": [1.5 for _ in starts]}

        return Reply()


def test_the_download_is_paced_complete_and_kept_in_memory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clock, http = [0.0], Http(fail=1)

    def sleep(seconds):
        clock[0] += seconds
    now = nd.START.timestamp() + 1200 * ch.HOUR + 60
    found = nd.fetch_candles(http, now, sleep, lambda: clock[0])
    assert len(found) == 1200 and found[-1][0] + ch.HOUR <= now
    assert all((c["to"] - c["from"]) / ch.HOUR < 500 for c in http.calls)
    assert len(http.calls) == 4 and clock[0] >= 3 * 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("http", [Http(fail=2), Http(status=403), Http(shift=1800)])
def test_a_refusal_ends_the_download(http):
    with pytest.raises(nd.Refused):
        nd.fetch_candles(http, nd.START.timestamp() + 700 * ch.HOUR, lambda _: None)
    assert len(http.calls) <= 2


def test_the_first_saved_value_wins():
    found = {"daily": {}, "points": {}}

    def raw(price, stamp):
        return json.dumps([{"ab": "usdt", "ps": [{"bp": 0, "sp": price, "ts": stamp}]}]).encode()
    for doc in (raw(5, "2026-01-02T00:00:00Z"), raw(6, "2026-01-02T00:00:00Z"), raw(7, "2026-01-02T10:28:51Z"),
                raw(8, "2026-01-02T10:28:51Z"), raw(10, "1978-12-05T20:00:00Z"), b"{", b'[{"USD": {}}]'):
        saved_record.add(found, doc)
    assert found["daily"] == {"usdt": {"2026-01-02": 5.0}} and list(found["points"]["usdt"].values()) == [7.0]


def test_saved_versions_are_read_from_the_oldest_commit():
    old, new, none = "a" * 40, "b" * 40, "0" * 40
    log = f"@20\n\n:100644 100644 {old} {new} M\tx\n@10\n\n:000000 100644 {none} {old} A\tx\n@30\n:1 0 {new} {none} D\tx\n"
    assert saved_record.versions(log) == [old, new]


def test_the_rehearsal_keeps_nothing_and_the_log_shows_only_a_status(tmp_path, monkeypatch, strong):
    monkeypatch.chdir(tmp_path)
    lines, key = [], "CQ" + "A" * 41 + "="
    env = {ch.OWNER_KEY: key}
    assert nd.main(["rehearse"], env, lines.append, lambda *_: ready(strong)) == 0
    assert not (tmp_path / ".study-out").exists()
    assert nd.main(["run"], env, lines.append, lambda *_: ready(strong)) == 0
    assert (tmp_path / ".study-out/run/owner/result.bin").is_file()

    def refuse(*_):
        raise nd.Refused
    assert nd.main(["run"], env, lines.append, refuse) == 1
    assert "study: failed (Refused)" in lines
    assert all(line.startswith("study: ") and "." not in line and "%" not in line for line in lines)
