import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import past_weeks as pw
import weekly_shadow as ws

WEEK, BASIS, ASK_DAY = "2026-11-21", "2026-11-21", "2026-11-22"
PUSHED = "2026-11-22T04:31:00Z"
TARGET = "2026-11-28"


def daily(until: str, step: float = 1.0) -> dict:
    end = date.fromisoformat(until)
    days = [(end - timedelta(days=i)).isoformat() for i in range(120)][::-1]
    return {"codes": {code: {day: [None, 1000.0 + step * i] for i, day in enumerate(days)} for code in ws.MAIN_CODES}}


def entry(price: float) -> dict:
    return {"target": TARGET, "low": price * 0.95, "likely": price, "high": price * 1.05, "basis": price,
            "method": "m", "actual": 7.0, "actualDate": "x", "hit": True}


def logged(price: float = 1119.0) -> dict:
    return {BASIS: {"date": BASIS, "codes": {code: entry(price) for code in ws.MAIN_CODES}}}


def reader(docs: dict):
    return lambda ref, logical: docs.get((ref, logical))


def chosen(**kwargs):
    given = {"logged": logged(), "docs": {("a", pw.DAILY): daily(ASK_DAY), ("b", pw.DAILY): daily(BASIS)}, **kwargs}
    pushes = [[ASK_DAY, "2026-11-22T04:30:00Z", "a"], [ASK_DAY, PUSHED, "b"]]
    return pw.choose(WEEK, pushes, given["logged"], [], reader(given["docs"]))


def test_the_first_snapshot_whose_last_close_is_the_logged_basis_is_used():
    found = chosen()
    assert (found["basis"], found["ref"], len(found["requests"])) == (BASIS, "b", 5)
    data = json.loads(found["requests"][0]["params"]["messages"][0]["content"])
    assert data["last_close"] == [BASIS, 1119.0] and data["target_date"] == TARGET and data["news"] == []
    assert all(day <= BASIS for day, _ in data["daily_closes"] + data["weekly_closes"])


def test_the_request_is_the_live_one():
    found = chosen()
    points = [{"date": d, "price": p[1]} for d, p in daily(BASIS)["codes"]["usd"].items()]
    assert found["requests"][0] == ws.request_for("usd", points, [])


def test_a_week_with_a_different_basis_price_is_left_out():
    assert chosen(logged=logged(5.0)) is None


@pytest.mark.parametrize("log, source", [
    ({}, "published"),
    ({BASIS: {"date": BASIS, "codes": {c: {"target": TARGET, "low": 1.0, "likely": 2.0, "high": 3.0}
                                       for c in ws.MAIN_CODES}}}, "both"),
])
def test_a_log_entry_without_a_basis_uses_the_forecast_published_in_that_snapshot(log, source):
    doc = {"basis": {"date": BASIS, "price": 1119.0}, "target": TARGET, "low": 1.0, "likely": 2.0, "high": 3.0,
           "method": "m"}
    docs = {("b", pw.DAILY): daily(BASIS), **{("b", f"v1/ai/forecast/{c}"): doc for c in ws.MAIN_CODES}}
    found = chosen(logged=log, docs=docs)
    assert set(found["sources"].values()) == {source} and len(found["requests"]) == 5


def answer(request: dict, low=1100.0, middle=1120.0, high=1150.0) -> dict:
    text = json.dumps({"low": low, "middle": middle, "high": high})
    return {"custom_id": request["custom_id"], "result": {"type": "succeeded", "message": {
        "model": ws.MODEL, "stop_reason": "end_turn", "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 1000, "output_tokens": 2000}}}}


def test_answers_are_scored_against_the_default_and_no_change():
    found = chosen()
    plan = {"weeks": [found], "daily": daily("2026-12-20")}
    actual = plan["daily"]["codes"]["usd"][TARGET][1]
    lines = [answer(r) for r in found["requests"]]
    lines[4]["result"]["message"]["stop_reason"] = "max_tokens"
    body = pw.score(plan, lines)
    total = body["result"]["prompts"][ws.PROMPT_ID]
    assert (total["scored"], total["weeks"]) == (4, 1) and len(body["rejected"]) == 1
    assert {r["actual"] for r in body["result"]["rows"]} == {actual}
    assert total["noChangeError"] == pytest.approx(abs(1119.0 / actual - 1))
    assert body["result"]["byWeek"][BASIS]["shadow"] == total["shadow"]
    assert body["cost"]["usd"] == pytest.approx(5 * (0.002 + 0.02))


class Reply:
    status_code = 200

    def __init__(self, body):
        self.content = body.encode()


class Http:
    def __init__(self, batches, lines=()):
        self.batches, self.lines, self.posts = batches, lines, 0

    def request(self, method, url, headers, json, timeout, allow_redirects):
        if method == "POST":
            self.posts += 1
            return Reply(dump(made(len(json["requests"]))))
        if url.endswith("/results"):
            return Reply("\n".join(map(dump, self.lines)))
        return Reply(dump({"data": self.batches, "has_more": False}))


def dump(value) -> str:
    return json.dumps(value)


def made(count: int, at="2026-12-24T03:00:00Z") -> dict:
    return {"id": "msgbatch_1", "created_at": at, "processing_status": "ended",
            "request_counts": {"succeeded": count, "processing": 0}}


def planned(tmp_path, copies: int = 1, basis: str = BASIS) -> list:
    week = {**chosen(), "basis": basis}
    (tmp_path / "plan.json").write_text(json.dumps({"weeks": [week] * copies, "daily": {}}))
    return week["requests"]


def test_one_batch_is_sent_and_a_rerun_only_collects(tmp_path):
    lines = [answer(r) for r in planned(tmp_path)]
    env = {"ANTHROPIC_API_KEY": "k"}
    first = Http([made(9, "2026-12-20T00:00:00Z")], lines)
    assert pw.ask(env, tmp_path, print, first) == 0 and first.posts == 1
    again = Http([made(5)], lines)
    assert pw.ask(env, tmp_path, print, again) == 0 and again.posts == 0
    assert len(json.loads((tmp_path / "answers.json").read_text())) == 5


@pytest.mark.parametrize("change", [{"copies": 7}, {"basis": "2026-10-31"}])
def test_a_plan_over_the_limit_or_before_the_cutoff_is_never_sent(tmp_path, change):
    planned(tmp_path, **change)
    http = Http([])
    with pytest.raises(ws.Stop):
        pw.ask({"ANTHROPIC_API_KEY": "k"}, tmp_path, print, http)
    assert http.posts == 0


def test_every_listed_snapshot_is_after_the_cutoff_and_inside_its_week():
    for week, pushes in json.loads(pw.SNAPSHOTS.read_text()).items():
        start = date.fromisoformat(week)
        assert start > pw.KNOWN_UNTIL and start.weekday() == 5
        assert all(1 <= (date.fromisoformat(day) - start).days <= ws.LAST_SEND_DAY for day, _, _ in pushes)
        assert pushes == sorted(pushes, key=lambda p: p[1])
