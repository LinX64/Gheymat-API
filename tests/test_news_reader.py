import json
from datetime import date, timedelta
from pathlib import Path

import pytest
import requests

import news_reader as nr
import test_day_record as base

saved_state = base.saved_state
ENV = {**base.ENV, "ANTHROPIC_API_KEY": "k"}
KEYS = base.headline_log.state_keys(ENV, nr.INFO)
NIGHT, THURSDAY = base.NIGHT, base.THURSDAY
FRIDAY, SATURDAY = date(2026, 12, 25), date(2026, 12, 26)
SAID = {"dollar": {"large": 0.9, "lean": "up", "probability": 0.8},
        "coins": {"large": 0.1, "lean": "down", "probability": 0.6}}


class Http:
    def __init__(self, answer=SAID, status=200, stop="end_turn", usage=None, error=None):
        self.answer, self.status_code, self.stop, self.error, self.calls = answer, status, stop, error, []
        self.usage = {"input_tokens": 1000, "output_tokens": 500} if usage is None else usage

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return self

    def json(self):
        return {"stop_reason": self.stop, "usage": self.usage,
                "content": [{"type": "text", "text": json.dumps(self.answer)}]}


def read(now=NIGHT, hub=None, http=None, mode="live", env=ENV):
    lines, http = [], http or Http()
    assert nr.record(env, lines.append, now, hub or base.Hub(), http, mode) == 0
    return lines, http


def kept():
    return {p.name: p.read_bytes() for p in nr.OUT.glob("*.bin")}


def body(day):
    return nr.dr.opened(kept()[f"{day}.bin"], KEYS, nr.REQUIRED)


def test_a_dry_run_calls_nothing_and_stores_nothing():
    lines, http = read(mode="dry", env=base.ENV)
    assert not http.calls and not nr.OUT.exists()
    assert "dry, nothing stored" in lines[0] and "headlines 1" in lines[0] and "cost $0.0000" in lines[0]
    assert "words" not in str(lines)


def test_a_trial_asks_once_and_stores_nothing_even_when_the_day_is_sealed():
    read()
    sealed = kept()
    lines, http = read(mode="trial", hub=base.Hub(sealed))
    assert len(http.calls) == 1 and kept() == sealed
    assert "trial, nothing stored" in lines[0] and "out 500" in lines[0] and "words" not in str(lines)


def test_a_live_run_seals_the_answer_with_what_it_saw_before_the_opening():
    lines, http = read()
    (url, sent), = http.calls
    assert url == nr.endpoints.AI_MESSAGES and sent["headers"]["x-api-key"] == "k"
    request = sent["json"]
    assert request["model"] == "claude-opus-5-6" and request["output_config"] == {
        "effort": "max", "format": {"type": "json_schema", "schema": nr.SCHEMA}}
    seen = json.loads(request["messages"][0]["content"])
    assert seen["headlines"] == [[-12, "c", "words"]] and set(seen["markets"]) == {"dollar", "coins"}
    assert len(seen["markets"]["coins"]["recent_daily_moves_percent"]) == nr.MOVES
    assert seen["closed_hours"] == 8
    found = body(THURSDAY)
    assert found["answer"] == SAID and found["late"] is False and found["basisDay"] == "2026-12-23"
    assert found["request"] == request and found["cost"] == pytest.approx(1000 * 4e-6 + 500 * 20e-6)
    assert found["odds"]["dollar"]["base"] == pytest.approx(0.2, abs=0.01)
    assert 0 <= found["odds"]["dollar"]["range"] <= 1 and found["outcomes"] == {}
    assert "cost $0.0140" in lines[0] and "words" not in str(lines)


def test_one_answer_per_market_day():
    read()
    first = kept()
    lines, http = read(hub=base.Hub(first))
    assert not http.calls and "sealed already" in lines[0] and kept() == first


def add_points(*days, step=1000):
    for code in nr.dr.CODES:
        doc = nr.dr.saved(f"v1/intraday/{code}")
        hours = (20, 23) if code in nr.dr.METALS else (23,)
        price = [p for p in doc["points"] if nr.dr.local(p["ts"]).hour == hours[0]][-1]["price"]
        added = [base.point(day, hour, price + step * (index + 1))
                 for index, day in enumerate(days) for hour in hours]
        base.write(f"v1/intraday/{code}", {"points": [*doc["points"], *added]})


def add_daily(*days):
    daily = nr.dr.saved("v1/daily.json")
    for code, series in daily["codes"].items():
        doc = nr.dr.saved(f"v1/intraday/{code}")
        for day in (base.MONDAY, base.MONDAY + timedelta(days=1), base.WEDNESDAY, *days):
            series[day.isoformat()] = [None, nr.dr.own_closes(doc, code, day)[day][0]]
    base.write("v1/daily.json", daily)


def news_at(day):
    base.headline(day, 22, f"n{day}")


def test_the_next_run_adds_what_happened_and_scores_one_unit_per_day():
    read()
    add_points(THURSDAY, FRIDAY)
    add_daily(THURSDAY)
    news_at(THURSDAY)
    read(base.tehran(SATURDAY, 1), hub=base.Hub(kept()))
    found = body(SATURDAY)
    seen = found["outcomes"]["2026-12-24"]
    assert set(seen) == {"dollar", "coins"} and seen["dollar"]["move"] > 0
    gained = nr.daily_gains([body(THURSDAY), found])
    assert {claim: len(values) for claim, values in gained.items()} == dict.fromkeys(nr.CLAIMS, 1)
    assert found["looks"]["lean"] == {"days": 1}


def test_a_day_not_yet_in_the_daily_history_is_scored_later():
    read()
    add_points(THURSDAY, FRIDAY)
    news_at(THURSDAY)
    read(base.tehran(SATURDAY, 1), hub=base.Hub(kept()))
    assert body(SATURDAY)["outcomes"] == {}


@pytest.mark.parametrize("hole", ["2026-12-23", "2026-12-24"])
def test_a_hole_in_the_daily_history_is_scored_once_it_is_filled(hole):
    read()
    days = [date(2026, 12, number) for number in (22, 23, 24)]
    full = {code: {day.isoformat(): 100 + day.day for day in days} for code in ("usd", *nr.fc.COINS)}
    holed = {code: {day: price for day, price in series.items() if day != hole} for code, series in full.items()}
    assert nr.outcomes([body(THURSDAY)], holed, days) == {}
    assert set(nr.outcomes([body(THURSDAY)], full, days)["2026-12-24"]) == {"dollar", "coins"}


def test_a_closed_market_day_is_left_out_of_the_score():
    read()
    news_at(THURSDAY)
    add_points(THURSDAY, FRIDAY, step=0)
    add_daily(THURSDAY)
    read(base.tehran(SATURDAY, 1), hub=base.Hub(kept()))
    assert body(SATURDAY)["outcomes"] == {"2026-12-24": {}}
    assert nr.daily_gains([body(THURSDAY), body(SATURDAY)])["lean"] == []


@pytest.mark.parametrize("codes, hours", [(nr.dr.CODES, (10, 17)), (nr.fc.COINS, (10, 17, 23))])
def test_nothing_is_asked_when_the_evening_was_never_published(codes, hours):
    for code in codes:
        base.write(f"v1/intraday/{code}", {"points": [base.point(base.WEDNESDAY, hour, 5) for hour in hours]})
    http = Http()
    with pytest.raises(nr.dr.NotReady, match="evening close"):
        read(http=http)
    assert not http.calls


def test_nothing_is_asked_on_the_day_the_market_is_closed():
    with pytest.raises(nr.dr.NotReady, match="closed today"):
        read(base.tehran(FRIDAY, 1))


def test_a_late_answer_is_marked_and_never_scored():
    read(base.tehran(THURSDAY, 15))
    found = body(THURSDAY)
    assert found["late"] is True
    later = {**found, "day": "2026-12-26", "outcomes": {"2026-12-24": {"dollar": {"move": 1, "large": True}}}}
    assert nr.daily_gains([found, later])["lean"] == []


def spent(cost, made):
    return {"2026-12-22.bin": nr.dr.sealed({"day": "2026-12-22", "made": made.isoformat(), "basisDay": "2026-12-21",
                                            "late": True, "odds": {}, "answer": None, "cost": cost,
                                            "outcomes": {}}, KEYS)}


def test_the_monthly_cap_stops_the_call():
    http = Http()
    with pytest.raises(nr.dr.NotReady, match="cap"):
        read(hub=base.Hub(spent(nr.CAP_USD - nr.WORST_USD + 0.01, NIGHT)), http=http)
    assert not http.calls
    read(hub=base.Hub(spent(100, NIGHT - timedelta(days=60))), http=http)
    assert http.calls


def test_no_call_when_the_spend_cannot_be_read():
    http = Http()
    with pytest.raises(nr.dr.NotReady, match="spend cannot be read"):
        read(hub=base.Hub(b"not a zip"), http=http)
    assert not http.calls


@pytest.mark.parametrize("http, cost", [
    (Http(stop="refusal"), 0.014),
    (Http(answer={"dollar": SAID["dollar"]}), 0.014),
    (Http(answer={**SAID, "coins": {**SAID["coins"], "probability": 0.2}}), 0.014),
    (Http(answer={**SAID, "coins": {**SAID["coins"], "large": True}}), 0.014),
    (Http(answer=[1]), 0.014),
    (Http(usage={}), nr.WORST_USD),
    (Http(error=requests.Timeout()), nr.WORST_USD)])
def test_a_bad_reply_is_kept_without_an_answer_or_counted_at_the_most(http, cost):
    read(http=http)
    found = body(THURSDAY)
    assert found["cost"] == pytest.approx(cost)
    assert found["answer"] is None or cost == nr.WORST_USD


def test_an_unreadable_reply_counts_at_the_most():
    class Broken(Http):
        def json(self):
            raise ValueError

    read(http=Broken())
    assert body(THURSDAY)["stop"] == "unreadable" and body(THURSDAY)["cost"] == pytest.approx(nr.WORST_USD)


def test_a_refused_request_stores_nothing():
    with pytest.raises(nr.dr.NotReady, match="status 400"):
        read(http=Http(status=400))
    assert not nr.OUT.exists()


@pytest.mark.parametrize("damage, reason", [
    (lambda: nr.dr.headline_log.log_path(nr.dr.STATE).unlink(), "no headlines"),
    (lambda: nr.dr.headline_log.log_path(nr.dr.STATE).write_text("x", encoding="ascii"), "headlines unreadable"),
    (lambda: base.write("v1/daily.json", {"codes": {"usd": {"2026-12-20": [None, 1]}}}), "history too short")])
def test_missing_inputs_stop_the_run_before_any_call(damage, reason):
    damage()
    http = Http()
    with pytest.raises(nr.dr.NotReady, match=reason):
        read(http=http)
    assert not http.calls


@pytest.mark.parametrize("env", [{}, base.ENV])
def test_a_live_run_needs_both_keys(env):
    with pytest.raises(nr.dr.NotReady, match="key"):
        read(env=env)


def test_the_request_stays_under_the_size_limit_by_dropping_the_oldest_headlines():
    lines = [["c", f"{index} " + "x" * 1000] for index in range(150)]
    sent = nr.request_body({"headlines": lines})
    assert len(json.dumps(sent, ensure_ascii=False).encode("utf-8")) <= nr.MAX_BYTES
    assert json.loads(sent["messages"][0]["content"])["headlines"][-1] == lines[-1]
    assert nr.WORST_USD == pytest.approx(0.56)


def test_the_scoring_rule_is_fixed():
    assert (nr.LOOKS, nr.TAIL, nr.CLAIMS) == ((120, 250), 0.005, ("largeVsBase", "largeVsRange", "lean"))
    record = {"answer": SAID, "odds": {name: {"base": 0.2, "range": 0.3} for name in nr.GROUPS}}
    seen = {"dollar": {"large": True, "move": 0.1}, "coins": {"large": False, "move": 0}}
    found = nr.gains(record, seen)
    assert found["largeVsBase"] == pytest.approx(((0.64 - 0.01) + (0.04 - 0.01)) / 2)
    assert found["largeVsRange"] == pytest.approx(((0.49 - 0.01) + (0.09 - 0.01)) / 2)
    assert found["lean"] == pytest.approx(0.25 - 0.04)


def test_the_looks_use_only_the_first_days(monkeypatch):
    monkeypatch.setattr(nr, "DRAWS", 200)
    values = [0.1, 0.2] * 60 + [-5.0] * 10
    found = nr.looks({"lean": values, "largeVsBase": values[:119]})
    assert found["lean"]["days"] == 130 and "250" not in found["lean"] and set(found["largeVsBase"]) == {"days"}
    look = found["lean"]["120"]
    assert look["gain"] == pytest.approx(0.15) and 0.1 < look["interval99"][0] <= look["interval99"][1] < 0.2


@pytest.mark.parametrize("error, line", [
    (nr.dr.NotReady("why"), "::error::news read: not sealed, why"),
    (KeyError("secret"), "::error::news read: failed (KeyError)")])
def test_a_failure_is_logged_without_its_details(monkeypatch, error, line):
    def fail(*_):
        raise error

    lines = []
    monkeypatch.setattr(nr, "record", fail)
    assert nr.main({"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t"}, lines.append) == 1
    assert lines == [line]


def test_the_job_gets_the_model_key_only_when_it_asks():
    text = (Path(__file__).resolve().parent.parent / ".github/workflows/report.yml").read_text()
    job = text.split("\n  news-read:\n")[1].split("\n  compare:\n")[0]
    assert "ANTHROPIC_API_KEY: ${{ (inputs.live || inputs.trial) && secrets.ANTHROPIC_API_KEY || '' }}" in job
    assert "cache/save" not in job and "write" not in job and "name: news-read\n" in job
