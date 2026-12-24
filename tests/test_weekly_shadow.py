import base64
import json
import pathlib
import re
import sys
from datetime import date, datetime, timedelta, timezone

import pytest
import requests

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import accuracy_report as ar
import endpoints
import forecast_track as ft
import headline_log
import weekly_shadow as ws

KEY = base64.b64encode(bytes(range(32))).decode()
NOW = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
SUNDAY = NOW - timedelta(days=2)
BASIS = "2026-12-19"
TARGET = "2026-12-26"
BATCH = "msgbatch_01abc"
NOTHING = "weekly: not asked yet, 0 of 5 ready"
PUBLISH = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()


class Reply:
    def __init__(self, body, status=200):
        self.status_code = status
        self.content = (body if isinstance(body, str) else json.dumps(body)).encode()


class Http:
    def __init__(self, batches=(), results=(), more=False, error=None, status=200):
        self.batches, self.results, self.more = list(batches), list(results), more
        self.error, self.status, self.calls = error, status, []

    def request(self, method, url, headers, json, timeout, allow_redirects):
        self.calls.append((method, url, json))
        assert headers["x-api-key"] == "k" and allow_redirects is False and sum(timeout) < 10
        if self.error:
            raise self.error
        if url.endswith("/results"):
            return Reply("\n".join(map(to_text, self.results)), self.status)
        if method == "POST":
            return Reply({"id": BATCH}, self.status)
        return Reply({"data": self.batches, "has_more": self.more}, self.status)

    def posted(self):
        return [body for method, _, body in self.calls if method == "POST"]


def to_text(line):
    return json.dumps(line)


def batch(created="2026-12-20T05:00:00Z", status="ended", count=2, name=BATCH):
    return {"id": name, "created_at": created, "processing_status": status,
            "request_counts": {"processing": 0, "succeeded": count, "errored": 0, "canceled": 0, "expired": 0}}


def result(code="usd", low=95, middle=101, high=108, stop="end_turn", basis=BASIS, prompt=ws.PROMPT_ID):
    text = json.dumps({"low": low, "middle": middle, "high": high})
    return {"custom_id": f"{code}_{basis}_{prompt}", "result": {"type": "succeeded", "message": {
        "model": ws.MODEL, "stop_reason": stop, "content": [{"type": "text", "text": text}]}}}


def prices(last=100.0, days=200, end=BASIS):
    end = date.fromisoformat(end)
    return {(end - timedelta(days=i)).isoformat(): [None, last if i == 0 else 90.0] for i in range(days)}


DAILY = {"codes": {"usd": prices(), "eur": prices(), "sek": prices()}}


@pytest.fixture
def env(tmp_path):
    values = {ws.FLAG: "on", "ANTHROPIC_API_KEY": "k", "GHEYMAT_PAYLOAD_KEY": KEY, "GHEYMAT_STATE_DIR": str(tmp_path)}
    entry = {"target": TARGET, "low": 90.0, "likely": 100.0, "high": 110.0, "basis": 100.0, "method": "m",
             "actual": None, "actualDate": None, "hit": None}
    save(values, [{"date": BASIS, "codes": {"usd": dict(entry), "eur": dict(entry), "sek": dict(entry)}}])
    return values


def save(env, records):
    keys = headline_log.state_keys(env, ft.INFO)
    (pathlib.Path(env["GHEYMAT_STATE_DIR"]) / ft.FILE_NAME).write_bytes(ft._encrypt(keys, records))


def saved(env):
    keys = headline_log.state_keys(env, ft.INFO)
    return ft._decrypt(keys, (pathlib.Path(env["GHEYMAT_STATE_DIR"]) / ft.FILE_NAME).read_bytes())


def run(env, http, now=NOW, daily=DAILY):
    lines = []
    assert ws.main(env, now, http, lambda: daily, lines.append) == 0
    return lines


def test_nothing_happens_without_the_switch(env):
    http = Http()
    assert run({**env, ws.FLAG: ""}, http) == [] and http.calls == []


def test_a_missing_key_makes_no_call_and_ends_well(env):
    http = Http()
    assert run({**env, "ANTHROPIC_API_KEY": " "}, http) == ["weekly: stopped (no key)"] and http.calls == []
    assert run({**env, "GHEYMAT_PAYLOAD_KEY": ""}, http)[-1] == "weekly: stopped (no log)" and http.calls == []


def test_one_request_per_main_code_with_the_frozen_prompt(env):
    http = Http()
    assert run(env, http) == ["weekly: asked for 2 of 5"]
    assert [c[0] for c in http.calls] == ["GET", "POST"] and http.calls[1][1] == endpoints.AI_BATCHES
    (body,) = http.posted()
    assert [r["custom_id"] for r in body["requests"]] == [f"usd_{BASIS}_{ws.PROMPT_ID}", f"eur_{BASIS}_{ws.PROMPT_ID}"]
    params = body["requests"][0]["params"]
    assert params["model"] == "claude-opus-5-6" and params["system"] == ws.SYSTEM
    assert not {"temperature", "thinking", "fallbacks", "stream"} & set(params)
    data = json.loads(params["messages"][0]["content"])
    assert data["last_close"] == [BASIS, 100.0] and data["target_date"] == TARGET
    assert len(data["daily_closes"]) == ws.DAILY_CLOSES and data["weekly_closes"][-1] == [BASIS, 100.0]
    assert "gheymat" not in json.dumps(body).lower()


def test_the_prompt_is_frozen():
    assert ws.PROMPT_ID == ws.fingerprint() == "91ae203635ea"


@pytest.mark.parametrize("name,value", [
    ("MODEL", "other"), ("EFFORT", "low"), ("MAX_TOKENS", 1), ("SYSTEM", "other"), ("SCHEMA", {}),
    ("MAIN_CODES", {"usd": "Dollar"}), ("DAILY_CLOSES", 91), ("WEEKLY_CLOSES", 105), ("WEEKLY_STEP", 5),
    ("NEWS_DAYS", 14), ("NEWS_LINES", 41)])
def test_anything_that_shapes_the_question_changes_the_fingerprint(monkeypatch, name, value):
    monkeypatch.setattr(ws, name, value)
    assert ws.fingerprint() != ws.PROMPT_ID


def test_a_new_message_layout_changes_the_fingerprint(monkeypatch):
    monkeypatch.setattr(ws, "news_lines", lambda rows, basis: [])
    assert ws.fingerprint() != ws.PROMPT_ID


def test_an_answer_keeps_the_fingerprint_it_was_asked_with(env):
    assert run(env, Http([batch()], [result(prompt="0123456789ab")])) == ["weekly: recorded 1 of 1"]
    assert saved(env)[0]["weekly"]["usd"]["prompt"] == "0123456789ab"


def test_the_first_days_wait_for_every_main_code(env):
    http = Http()
    for now in (SUNDAY, SUNDAY + timedelta(days=1)):
        assert run(env, http, now=now) == ["weekly: not asked yet, 2 of 5 ready"]
    assert http.posted() == []
    entry = saved(env)[0]["codes"]["usd"]
    save(env, [{"date": BASIS, "codes": {code: entry for code in ws.MAIN_CODES}}])
    daily = {"codes": {code: prices() for code in ws.MAIN_CODES}}
    assert run(env, http, now=SUNDAY, daily=daily) == ["weekly: asked for 5 of 5"]


def test_nothing_is_asked_too_late_to_be_read_the_same_week(env):
    http = Http()
    assert run(env, http, now=NOW + timedelta(days=1)) == ["weekly: asked for 2 of 5"]
    for days in (2, 3):
        assert run(env, http, now=NOW + timedelta(days=days)) == ["weekly: too late to ask this week"]
    assert len(http.posted()) == 1
    assert run(env, Http([batch("2026-12-23T13:00:00Z")], [result()]),
               now=NOW + timedelta(days=2)) == ["weekly: recorded 1 of 1"]


def test_news_stops_at_the_end_of_the_basis_day():
    rows = [{"first_seen": f"{stamp}Z", "summary_en": stamp} for stamp in (
        "2026-12-12T20:29:59", "2026-12-12T20:30:00", "2026-12-19T20:29:59", "2026-12-19T20:30:00")]
    kept = ws.news_lines([*rows, {"first_seen": "2026-12-18T00:00:00Z", "summary_en": None}], date(2026, 12, 19))
    assert [text for _, text in kept] == ["2026-12-12T20:30:00", "2026-12-19T20:29:59"]


def test_prices_after_the_basis_or_different_from_the_record_are_not_used(env):
    later = {**prices(), "2026-12-20": [None, 500.0]}
    http = Http()
    run(env, http, daily={"codes": {"usd": later, "eur": prices(last=101.0)}})
    (request,) = http.posted()[0]["requests"]
    assert request["custom_id"] == f"usd_{BASIS}_{ws.PROMPT_ID}" and "500" not in request["params"]["messages"][0]["content"]


def test_a_request_over_the_size_limit_is_not_sent(env, monkeypatch):
    monkeypatch.setattr(ws, "MAX_REQUEST_BYTES", 100)
    http = Http()
    assert run(env, http) == [NOTHING] and http.posted() == []


def test_a_record_from_last_week_is_not_used(env):
    http = Http()
    assert run(env, http, now=NOW + timedelta(days=7)) == [NOTHING] and http.posted() == []


def test_an_unreadable_history_is_named(env):
    http = Http()
    assert run(env, http, daily=None) == ["weekly: stopped (no history)"] and http.posted() == []


def test_the_week_is_asked_once_even_when_local_state_is_lost(env):
    http = Http([batch(status="in_progress")])
    assert run(env, http) == [] and [c[0] for c in http.calls] == ["GET"]


@pytest.mark.parametrize("batches,more", [
    ([batch("2026-12-02T05:00:00Z", count=40)], False),
    ([batch("2026-12-02T05:00:00Z", count=1)], True),
])
def test_the_monthly_cap_stops_new_requests(env, batches, more):
    http = Http(batches, more=more)
    assert run(env, http) == ["weekly: stopped (monthly cap)"] and http.posted() == []


def test_the_cap_counts_only_this_month_and_stays_far_below_the_plan(env):
    http = Http([batch("2026-11-30T05:00:00Z", count=500)])
    assert run(env, http) == ["weekly: asked for 2 of 5"]
    assert ws.MONTHLY_CAP_USD <= 20 and ws.WORST_REQUEST_USD * len(ws.MAIN_CODES) * 5 < ws.MONTHLY_CAP_USD


def test_results_are_recorded_beside_the_default_with_time_and_model(env):
    before = saved(env)[0]["codes"]
    http = Http([batch()], [result(), result("eur", low=99, middle=98)])
    assert run(env, http) == ["weekly: recorded 1 of 2"]
    record = saved(env)[0]
    assert record["codes"] == before
    assert record["weekly"] == {"usd": {
        "target": TARGET, "low": 95, "likely": 101, "high": 108, "basis": 100.0, "method": ws.MODEL,
        "prompt": ws.PROMPT_ID, "submittedAt": "2026-12-20T05:00:00Z", "recordedAt": "2026-12-22T08:00:00Z",
        "actual": None, "actualDate": None, "hit": None}}
    again = Http([batch()], [result()])
    assert run(env, again) == [] and again.calls == []


@pytest.mark.parametrize("line", [
    result(stop="refusal"), result(stop="max_tokens"), result(stop="schema_enforcement_failed"), result(low=0),
    result(low=True), result(high=201), result(low=49), result("sek"), result("gbp"),
    {"custom_id": f"usd_{BASIS}_{ws.PROMPT_ID}", "result": {"type": "errored", "error": {}}}])
def test_an_unusable_answer_closes_the_week_without_a_forecast(env, line):
    http = Http([batch()], [line])
    assert run(env, http) == ["weekly: recorded 0 of 1"] and saved(env)[0]["weekly"] == {}
    assert run(env, Http()) == []


def test_an_answer_that_arrives_on_the_target_day_is_refused():
    record = {"codes": {"usd": {"target": TARGET, "basis": 100.0}}}
    late = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    made = {"at": NOW}
    assert ws.entry_of(result(), record, made, late) is None
    assert ws.entry_of(result(), record, made, late - timedelta(days=1)) is not None


@pytest.mark.parametrize("batches,results", [
    ([batch()], [{**result(), "custom_id": "other"}]), ([batch()], []), ([batch()], [result(basis="2026-12-12")]),
    ([batch(name="../x")], [result()])])
def test_a_batch_that_is_not_ours_changes_nothing(env, batches, results):
    before = saved(env)
    assert run(env, Http(batches, results))[0].startswith("weekly: stopped") and saved(env) == before


@pytest.mark.parametrize("http,line", [
    (Http(error=requests.Timeout()), "weekly: stopped (network)"),
    (Http(status=401), "weekly: stopped (status 401)"),
    (Http([{"id": BATCH}]), "weekly: failed (KeyError)")])
def test_failures_are_quiet_and_keep_the_log(env, http, line):
    before = saved(env)
    assert run(env, http) == [line] and saved(env) == before


def test_a_backup_restore_keeps_weekly_entries(env):
    folder = pathlib.Path(env["GHEYMAT_STATE_DIR"])
    keys = headline_log.state_keys(env, ft.INFO)
    save(env, [{"date": BASIS, "codes": {}, "weekly": {"usd": {"low": 1}}}])
    (folder / (ft.FILE_NAME + ".corrupt")).write_bytes(
        ft._encrypt(keys, [{"date": BASIS, "codes": {}, "weekly": {"eur": {"low": 2}}}]))
    state = ft.open_state(folder, lambda *_: None, env)
    assert state["records"][BASIS]["weekly"] == {"usd": {"low": 1}, "eur": {"low": 2}}


def test_the_report_scores_both_on_the_same_outcome(env):
    run(env, Http([batch()], [result(), result("eur")]))
    lines = []
    closes = {**prices(), "2026-12-26": [None, 109.0]}
    out = ws.report(env["GHEYMAT_STATE_DIR"], env, {"codes": {"usd": closes, "eur": prices()}}, lines.append)
    assert (out["recorded"], out["scored"]) == (2, 1) and out["missing"] == {BASIS: ["gbp", "aed", "try"]}
    assert list(out["prompts"]) == [ws.PROMPT_ID]
    found = out["prompts"][ws.PROMPT_ID]
    assert (found["scored"], found["weeks"]) == (1, 1)
    assert found["shadow"]["inside"] == 0 and found["default"]["inside"] == 1
    assert found["shadow"]["score"] == pytest.approx((13 + 10 * 1) / 109)
    assert found["default"]["score"] == pytest.approx(20 / 109)
    assert found["shadow"]["error"] == pytest.approx(1 - 101 / 109)
    assert found["noChangeError"] == found["default"]["error"] == pytest.approx(1 - 100 / 109)
    assert lines == ["report: weekly recorded=2 scored=1"]


def test_the_report_never_pools_two_prompts(env):
    run(env, Http([batch()], [result(), result("eur", high=120, prompt="0123456789ab")]))
    closes = {**prices(), "2026-12-26": [None, 109.0]}
    out = ws.report(env["GHEYMAT_STATE_DIR"], env, {"codes": {"usd": closes, "eur": closes}}, print)
    assert out["scored"] == 2 and {p: s["scored"] for p, s in out["prompts"].items()} == {
        ws.PROMPT_ID: 1, "0123456789ab": 1}
    assert out["prompts"]["0123456789ab"]["shadow"]["inside"] == 1


def test_the_report_survives_a_missing_or_broken_log(tmp_path, env):
    assert ws.report(tmp_path / "none", env, DAILY, print) is None
    lines = []
    (tmp_path / ft.FILE_NAME).write_bytes(b"broken")
    assert ws.report(tmp_path, env, DAILY, lines.append) is None and lines == ["report: weekly failed (Error)"]


def test_weekly_entries_never_reach_the_published_track_or_the_live_totals(env):
    run(env, Http([batch()], [result()]))
    state = ft.open_state(env["GHEYMAT_STATE_DIR"], lambda *_: None, env)
    state["records"][BASIS]["weekly"]["usd"].update(actual=100.0, hit=True)
    assert ft.own_track(state, "usd") == []
    assert ar.track_stats(env["GHEYMAT_STATE_DIR"], env)["scored"] == 0


def test_published_history_is_read_from_the_built_site(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GHEYMAT_SIGNING_KEY", raising=False)
    assert ws.published_daily() is None
    (tmp_path / "dist" / "v1").mkdir(parents=True)
    (tmp_path / "dist" / "v1" / "daily.json").write_text(json.dumps(DAILY))
    assert ws.published_daily() == DAILY


def test_the_step_is_off_by_default_bounded_and_cannot_fail_the_run():
    step = PUBLISH.split("- name: Weekly range shadow\n")[1].split("- name: ")[0]
    assert "vars.GHEYMAT_WEEKLY_SHADOW == 'on'" in step and "github.ref == 'refs/heads/master'" in step
    assert "continue-on-error: true\n" in step and "run: timeout 12 python tools/weekly_shadow.py\n" in step
    order = [PUBLISH.index(f"- name: {n}\n") for n in ("Run loop", "Weekly range shadow", "Save feed state")]
    assert order == sorted(order)
    assert not re.search(r"WEEKLY_SHADOW", PUBLISH.split("- name: Run loop\n")[1].split("- name: ")[0])
