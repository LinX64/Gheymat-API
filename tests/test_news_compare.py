import base64
import io
import json
import pathlib
import sys
import threading
import zipfile
from datetime import datetime, timezone

import pytest
import requests

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import gheymat_news as news
import headline_log as hl
import news_compare as cmp
import news_eval
import night_export

KEY = base64.b64encode(bytes(range(32))).decode()
NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)


def row(i, **over):
    return {"id": f"{i:016x}", "title": f"Secretheadline {i}", "category": "general", "model_effect": "usd_up",
            "model_confidence": "high", "model": "m", "ranking_version": 1, "description": "Body",
            "summary_en": "Logged english", "summary_fa": "خلاصه", **over}


def reply(effect="gold_up", confidence="low", stop="end_turn"):
    body = json.dumps({"en": "Dollar climbs.", "fa": "دلار بالا رفت.", "effect": effect, "confidence": confidence})
    return Resp(200, {"stop_reason": stop, "content": [{"type": "text", "text": body}]})


class Resp:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class Http:
    def __init__(self, *replies, default=None):
        self.replies, self.default, self.bodies = list(replies), default, []

    def post(self, url, **kwargs):
        self.bodies.append(kwargs["json"])
        answer = self.replies.pop(0) if self.replies else (self.default or reply())
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def setup(tmp_path):
    state = tmp_path / "state"
    private = tmp_path / "owner.key"
    public = night_export.keygen(private)
    hl.append(state, [row(1), row(2), row(3, description=None), row(4, model_effect=None)],
              hl.derive(base64.b64decode(KEY)), NOW)
    env = {"GHEYMAT_PAYLOAD_KEY": KEY, "GHEYMAT_OWNER_PUBKEY": public, "ANTHROPIC_API_KEY": "secretkey"}
    return state, private, env, tmp_path / "out" / "news.bin"


def run(setup, http, *extra, model="claude-sonnet-5-6"):
    state, _, env, out = setup
    lines = []
    code = cmp.main(["--model", model, "--state-dir", str(state), "--out", str(out), *extra],
                    environ=env, http=http, log=lines.append, sleep=lambda s: None)
    return code, lines


def opened(setup):
    _, private, _, out = setup
    plain = night_export.decrypt_report(private.read_bytes(), out.read_bytes())
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        return {n: [json.loads(x) for x in z.read(n).decode().splitlines()] for n in z.namelist()}


def test_archive_holds_blind_labels_and_both_prediction_sets(setup, tmp_path):
    http = Http()
    code, lines = run(setup, http)
    assert code == 0
    assert {b["model"] for b in http.bodies} == {"claude-sonnet-5-6"} and len(http.bodies) == 2
    files = opened(setup)
    assert set(files) == {"labels.jsonl", "predictions-claude-sonnet-5-6.jsonl", "predictions-logged.jsonl"}
    assert [set(r) for r in files["labels.jsonl"]] == [{"id", "title", "category", "description", "effect"}] * 2
    assert [r["effect"] for r in files["labels.jsonl"]] == ["", ""]
    assert files["predictions-claude-sonnet-5-6.jsonl"] == [
        {"id": row(i)["id"], "effect": "gold_up", "confidence": "low"} for i in (1, 2)]
    assert [r["effect"] for r in files["predictions-logged.jsonl"]] == ["usd_up", "usd_up"]
    text = "\n".join(lines)
    assert "Secretheadline" not in text and "secretkey" not in text and KEY not in text
    assert b"Secretheadline" not in setup[3].read_bytes()
    assert [p.name for p in setup[3].parent.iterdir()] == ["news.bin"]
    preds = tmp_path / "p.jsonl"
    preds.write_text("".join(json.dumps(r) + "\n" for r in files["predictions-claude-sonnet-5-6.jsonl"]))
    assert len(news_eval.load_predictions(preds)) == 2


def test_limit_takes_the_oldest_rows(setup):
    assert run(setup, Http(), "--limit", "1")[0] == 0
    assert [r["id"] for r in opened(setup)["labels.jsonl"]] == [row(1)["id"]]


def test_unusable_output_is_retried_once_then_marked_failed(setup):
    http = Http(default=reply(stop="max_tokens"))
    code, lines = run(setup, http, "--limit", "1")
    assert code == 0 and len(http.bodies) == 2
    assert opened(setup)["predictions-claude-sonnet-5-6.jsonl"] == [
        {"id": row(1)["id"], "effect": "unclear", "confidence": "low", "failed": True}]
    assert "unusable=1" in lines[-1] and "max_tokens=2" in lines[-1]


@pytest.mark.parametrize("response", [
    Resp(401), Resp(402), Resp(400), Resp(404),
    Resp(429, {"error": {"details": {"error_code": "enforced_spend_limit_reached"}}})])
def test_auth_credit_and_request_errors_stop_the_run(setup, response):
    code, lines = run(setup, Http(response, default=response))
    assert code == 1 and not setup[3].exists()
    assert f"status={response.status_code}" in lines[-1]


def test_a_fatal_status_midway_keeps_the_paid_answers(setup):
    code, lines = run(setup, Http(reply(), Resp(402)), "--workers", "1")
    assert code == 1 and "status=402" in lines[-1]
    files = opened(setup)
    assert [r["id"] for r in files["predictions-claude-sonnet-5-6.jsonl"]] == [row(1)["id"]]
    assert len(files["labels.jsonl"]) == 2


def test_an_answer_in_flight_during_a_fatal_status_is_kept(setup):
    started, failing = threading.Event(), threading.Event()

    class Overlap(Http):
        def post(self, url, **kwargs):
            if "Secretheadline 1" in json.dumps(kwargs["json"]):
                started.set()
                failing.wait(5)
                return reply()
            started.wait(5)
            failing.set()
            return Resp(402)

    code, _ = run(setup, Overlap(), "--workers", "2")
    assert code == 1
    assert [r["id"] for r in opened(setup)["predictions-claude-sonnet-5-6.jsonl"]] == [row(1)["id"]]


def test_a_fatal_status_on_the_first_row_starts_no_other(setup):
    http = Http(Resp(402))
    code, lines = run(setup, http, "--workers", "1")
    assert code == 1 and len(http.bodies) == 1 and not setup[3].exists()
    assert "skipped=1" in lines[-2] and "status=402" in lines[-1]


def test_rate_limit_is_retried(setup):
    http = Http(Resp(429, headers={"retry-after": "1"}), Resp(529))
    assert run(setup, http, "--limit", "1")[0] == 0 and len(http.bodies) == 3


def test_rows_lost_to_api_errors_are_left_out_and_counted(setup):
    code, lines = run(setup, Http(*[Resp(500)] * cmp.ATTEMPTS), "--limit", "2", "--workers", "1")
    assert code == 0 and "errors=1" in lines[-1]
    assert [r["id"] for r in opened(setup)["predictions-claude-sonnet-5-6.jsonl"]] == [row(2)["id"]]


def test_nothing_answered_writes_no_archive(setup):
    code, _ = run(setup, Http(default=Resp(500)))
    assert code == 1 and not setup[3].exists()


def test_no_rows_is_started_after_the_time_budget(setup, monkeypatch):
    monkeypatch.setattr(cmp, "BUDGET_SECONDS", 0)
    http = Http()
    code, lines = run(setup, http)
    assert code == 1 and not http.bodies and "skipped=2" in lines[-1]


@pytest.mark.parametrize("name", ["GHEYMAT_PAYLOAD_KEY", "GHEYMAT_OWNER_PUBKEY", "ANTHROPIC_API_KEY"])
def test_missing_secret_stops_before_any_call(setup, name):
    setup[2].pop(name)
    http = Http()
    assert run(setup, http)[0] == 2 and not http.bodies


def test_empty_log_is_an_error(setup, tmp_path):
    http = Http()
    assert run((tmp_path / "none", *setup[1:]), http)[0] == 2 and not http.bodies


def test_publish_requests_keep_the_default_model():
    item = {"title": "Dollar climbs", "desc": "", "category": "markets"}
    default, other = Http(), Http()
    news.summarize(default, "k", item, [])
    news.summarize(other, "k", item, [], model="claude-opus-5-6")
    assert default.bodies[0]["model"] == news.MODEL == "claude-haiku-5-5"
    assert {**other.bodies[0], "model": news.MODEL} == default.bodies[0]


def test_a_dropped_connection_is_retried(setup):
    http = Http(requests.ConnectionError(), requests.Timeout())
    code, lines = run(setup, http, "--limit", "1")
    assert code == 0 and len(http.bodies) == 3 and "answered=1" in lines[-1]


def test_rate_limits_are_retried_past_the_attempt_cap(setup):
    http = Http(*[Resp(429, headers={"retry-after": "0"})] * (cmp.ATTEMPTS + 2))
    code, lines = run(setup, http, "--limit", "1")
    assert code == 0 and "answered=1" in lines[-1]


def test_no_second_try_after_the_time_budget(setup, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(cmp.time, "monotonic", lambda: clock[0])

    class Slow(Http):
        def post(self, url, **kwargs):
            clock[0] += cmp.BUDGET_SECONDS
            return super().post(url, **kwargs)

    http = Slow(default=reply(stop="max_tokens"))
    code, lines = run(setup, http, "--limit", "1")
    assert code == 0 and len(http.bodies) == 1 and "unusable=1" in lines[-1]
