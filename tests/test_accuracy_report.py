import base64
import json
import math
import pathlib
import random
import re
import subprocess
import sys
import types
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import accuracy_report as ar
import forecast_track
import headline_log
import night_export

CLOSED = datetime(2026, 11, 20, 10, 30, tzinfo=UTC).timestamp()
NEAR_OPEN = datetime(2026, 11, 21, 4, 26, tzinfo=UTC).timestamp()
KEY = base64.b64encode(bytes(range(32))).decode()


def runner(stdout="0", code=0, raises=None):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, code, stdout=stdout, stderr="")
    run.calls = calls
    return run


def read_out(path):
    return dict(line.split("=", 1) for line in Path(path).read_text().splitlines())


def series(prices, start=datetime(2026, 1, 1)):
    return {(start + timedelta(days=i)).date().isoformat(): [p, p] for i, p in enumerate(prices)}


def test_artifact_name_uses_trading_day_that_just_ended():
    assert ar.artifact_name(CLOSED) == "report-2026-11-20"
    early = datetime(2026, 11, 20, 21, 30, tzinfo=UTC).timestamp()
    assert ar.artifact_name(early) == "report-2026-11-20"


@pytest.mark.parametrize("tehran_clock,expected", [
    ((2026, 11, 21, 1, 0), "report-2026-11-20"),
    ((2026, 11, 21, 2, 0), "report-2026-11-20"),
    ((2026, 11, 20, 18, 0), "report-2026-11-20"),
    ((2026, 11, 20, 7, 59), "report-2026-11-19"),
    ((2026, 11, 20, 8, 0), "report-2026-11-20"),
    ((2026, 11, 21, 7, 59), "report-2026-11-20"),
])
def test_artifact_name_trading_day_cases(tehran_clock, expected):
    moment = datetime(*tehran_clock, tzinfo=timezone(timedelta(hours=3, minutes=30)))
    assert ar.artifact_name(moment.timestamp()) == expected


def test_report_dispatches_share_one_name():
    one = datetime(2026, 11, 21, 1, 0, tzinfo=timezone(timedelta(hours=3, minutes=30))).timestamp()
    two = datetime(2026, 11, 21, 2, 0, tzinfo=timezone(timedelta(hours=3, minutes=30))).timestamp()
    assert ar.artifact_name(one) == ar.artifact_name(two)


def test_check_skips_when_artifact_exists(tmp_path):
    out = tmp_path / "o"
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(out)}
    fake = runner("1")
    assert ar.check(env, CLOSED, lambda *_: None, fake) is True
    assert read_out(out) == {"skip": "true", "name": "report-2026-11-20"}
    assert "report-2026-11-20" in fake.calls[0][2]


def test_check_runs_when_artifact_missing(tmp_path):
    out = tmp_path / "o"
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(out)}
    assert ar.check(env, CLOSED, lambda *_: None, runner("0")) is False
    assert read_out(out)["skip"] == "false"


def test_check_skips_when_lookup_fails(tmp_path):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o")}
    assert ar.check(env, CLOSED, lambda *_: None, runner(raises=OSError())) is True
    assert ar.check(env, CLOSED, lambda *_: None, runner("x", code=1)) is True


def test_force_ignores_existing_artifact(tmp_path):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o"), "REPORT_FORCE": "true"}
    fake = runner("1")
    assert ar.check(env, CLOSED, lambda *_: None, fake) is False
    assert fake.calls == []


def test_force_does_not_override_window(tmp_path):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o"), "REPORT_FORCE": "true"}
    assert ar.check(env, NEAR_OPEN, lambda *_: None, runner("0")) is True


def test_check_skips_when_window_opens_soon(tmp_path):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o")}
    fake = runner("0")
    assert ar.check(env, NEAR_OPEN, lambda *_: None, fake) is True
    assert fake.calls == []


OPEN_AT = datetime(2026, 11, 21, 4, 30, tzinfo=UTC).timestamp()


def test_check_gap_boundary(tmp_path):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o")}
    assert ar.check(env, OPEN_AT - 299, lambda *_: None, runner("0")) is True
    assert ar.check(env, OPEN_AT - 301, lambda *_: None, runner("0")) is False


def test_run_gap_boundary(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    monkeypatch.setattr(ar, "fetch_daily", lambda env, work, seconds=60: daily_of(["alpha"]))
    env = {"GITHUB_OUTPUT": str(tmp_path / "o"), "REPORT_OUT_DIR": str(tmp_path / "out")}
    logs = []
    assert ar.run(env, OPEN_AT - 299, logs.append, lambda: 0.0) == 0
    assert logs == ["report: skipped (window close)"]
    logs.clear()
    assert ar.run(env, OPEN_AT - 301, logs.append, lambda: 0.0) == 0
    assert any(line.startswith("report: codes=1") for line in logs)


@pytest.mark.parametrize("keyed", [None, "false"])
def test_check_does_not_skip_when_not_keyed(tmp_path, keyed):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o")}
    if keyed is not None:
        env["REPORT_KEYED"] = keyed
    fake = runner("0")
    logs = []
    assert ar.check(env, CLOSED, logs.append, fake) is False
    assert len(fake.calls) == 1 and logs == []
    assert read_out(tmp_path / "o")["skip"] == "false"


def test_run_exits_at_once_when_window_close(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: pytest.fail("fetched"))
    logs = []
    assert ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, NEAR_OPEN, logs.append, lambda: 0.0) == 0
    assert read_out(tmp_path / "o") == {"report": "false", "evaluated": "false"}


def test_invalid_key_and_missing_history_emit_not_evaluated(monkeypatch, tmp_path):
    out = tmp_path / "o"
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: pytest.fail("fetched"))
    ar.run({"GHEYMAT_OWNER_PUBKEY": "not-a-key", "GITHUB_OUTPUT": str(out)}, CLOSED, lambda *_: None, lambda: 0.0)
    assert read_out(out) == {"report": "false", "evaluated": "false"}
    out2 = tmp_path / "p"
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: None)
    ar.run({"GITHUB_OUTPUT": str(out2)}, CLOSED, lambda *_: None, lambda: 0.0)
    assert read_out(out2) == {"report": "false", "evaluated": "false"}


def test_main_exception_emits_not_evaluated(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha"]))
    monkeypatch.setattr(ar, "build", lambda *a, **k: 1 / 0)
    assert ar.main([], {"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, lambda *_: None, lambda: 0.0) == 0
    assert read_out(tmp_path / "o") == {"report": "false", "evaluated": "false"}


def test_quality_clean():
    q = ar.quality(series([100 + i for i in range(30)]))
    assert q["issues"] is False and q["days"] == 30


def test_quality_gap():
    s = series([100, 101])
    s["2026-02-01"] = [102, 102]
    q = ar.quality(s)
    assert q["gaps"] == 1 and q["issues"]


def test_quality_bad_closes_and_dates():
    s = series([100, 0, 101])
    s["2026-01-10"] = [None, None]
    s["nope"] = [1, 1]
    q = ar.quality(s)
    assert q["badCloses"] == 2 and q["badDates"] == 1


def test_quality_jump():
    q = ar.quality(series([100, 130, 131]))
    assert q["jumps"] == 1
    assert ar.quality(series([100, 124]))["jumps"] == 0


def test_quality_flat_runs():
    assert ar.quality(series([5] * 5 + [6]))["flatRuns"] == 0
    assert ar.quality(series([5] * 6))["flatRuns"] == 1
    assert ar.quality(series([5] * 13))["flatRuns"] == 1


def test_quality_recent_ignores_old_issues():
    q = ar.quality(series([100, 130] + [131 + i for i in range(200)]))
    assert q["jumps"] == 1 and q["issues"] is True and q["recentIssues"] is False
    assert ar.quality(series([100 + i for i in range(30)]))["recentIssues"] is False


def test_quality_recent_sees_issues_inside_the_window():
    assert ar.quality(series([100 + i for i in range(150)] + [500] * 6 + [501, 502]))["recentIssues"] is True
    assert ar.quality(series([100 + i for i in range(150)] + [400, 401]))["recentIssues"] is True
    old = series([5] * 6 + [100 + i for i in range(10)])
    assert ar.quality(old)["recentIssues"] is True
    assert ar.quality(old, date(2026, 9, 1))["recentIssues"] is False


def test_cross_check_counts():
    daily = {"alpha": {"2026-01-01": [100, 100], "2026-01-02": [100, 100], "2026-01-03": [100, 100]},
             "beta": {"2026-01-01": [50, 50]}}
    live = {"2026-01-01": {"alpha": 100.0, "beta": 50.0}, "2026-01-02": {"alpha": 101.5},
            "2026-01-03": {"alpha": 90.0, "gamma": 5.0}, "2026-01-04": {"alpha": 1.0}}
    out = ar.cross_check(daily, live)
    assert out["compared"] == 4
    assert out["over1"] == 2 and out["over3"] == 1
    assert out["codes"]["alpha"]["2026-01-02"] == pytest.approx(abs(100 / 101.5 - 1))


def test_cross_check_empty():
    assert ar.cross_check({"alpha": {}}, {})["compared"] == 0


def write_track(directory, env, records):
    master = base64.b64decode(env["GHEYMAT_PAYLOAD_KEY"])
    Path(directory).mkdir(exist_ok=True)
    (Path(directory) / forecast_track.FILE_NAME).write_bytes(
        forecast_track._encrypt(headline_log.derive(master, forecast_track.INFO), records))


def test_track_stats(tmp_path):
    env = {"GHEYMAT_PAYLOAD_KEY": KEY}
    write_track(tmp_path, env, [
        {"date": "2026-01-01", "codes": {"alpha": {"actual": 5, "hit": True}, "beta": {"actual": 5, "hit": False}}},
        {"date": "2026-01-08", "codes": {"alpha": {"actual": None, "hit": None}}},
        {"date": "2026-01-15", "codes": {"alpha": {"actual": 7, "hit": True}}},
    ])
    out = ar.track_stats(tmp_path, env)
    assert out["scored"] == 3 and out["hits"] == 2
    assert out["rate"] == pytest.approx(2 / 3)
    assert out["codes"]["alpha"] == {"scored": 2, "hits": 2, "above": 0, "below": 0}


def test_track_stats_above_below_and_days(tmp_path):
    env = {"GHEYMAT_PAYLOAD_KEY": KEY}
    write_track(tmp_path, env, [
        {"date": "2026-01-01", "codes": {
            "alpha": {"actual": 12, "low": 8, "high": 10, "hit": False},
            "beta": {"actual": 5, "low": 8, "high": 10, "hit": False}}},
        {"date": "2026-01-02", "codes": {
            "alpha": {"actual": 9, "low": 8, "high": 10, "hit": True},
            "beta": {"actual": "x", "low": 8, "high": 10, "hit": True}}},
        {"date": "2026-01-03", "codes": {
            "alpha": {"actual": None, "low": 8, "high": 10, "hit": None},
            "beta": {"actual": 20, "low": 8, "high": 10, "hit": False}}},
        {"date": "2026-01-04", "codes": {"alpha": {"actual": 11, "low": 8, "high": 10, "hit": False}}},
        {"date": "2026-01-05", "codes": {"alpha": {"actual": None, "low": 8, "high": 10, "hit": None}}},
    ])
    out = ar.track_stats(tmp_path, env)
    assert out["scored"] == 6 and out["hits"] == 2
    assert out["above"] == 3 and out["below"] == 1 and out["days"] == 4
    assert out["codes"]["alpha"] == {"scored": 3, "hits": 1, "above": 2, "below": 0}
    assert out["codes"]["beta"] == {"scored": 3, "hits": 1, "above": 1, "below": 1}


def test_track_stats_low_days_and_score(tmp_path):
    env = {"GHEYMAT_PAYLOAD_KEY": KEY}
    write_track(tmp_path, env, [
        {"date": "2026-01-01", "codes": {
            "alpha": {"actual": 12, "low": 8, "high": 10, "hit": False},
            "beta": {"actual": 5, "low": 8, "high": 10, "hit": False},
            "gamma": {"actual": 9, "low": 8, "high": 10, "hit": True}}},
        {"date": "2026-01-02", "codes": {
            "alpha": {"actual": 9, "low": 8, "high": 10, "hit": True},
            "beta": {"actual": 20, "low": 8, "high": 10, "hit": False}}},
        {"date": "2026-01-03", "codes": {"alpha": {"actual": None, "low": 8, "high": 10, "hit": None}}},
    ])
    out = ar.track_stats(tmp_path, env)
    assert out["days"] == 2 and out["lowDays"] == 1
    assert out["score"] == pytest.approx((22 / 12 + 32 / 5 + 2 / 9 + 2 / 9 + 102 / 20) / 5)


def test_track_stats_empty_shape(tmp_path):
    out = ar.track_stats(tmp_path, {"GHEYMAT_PAYLOAD_KEY": KEY})
    empty = {"scored": 0, "hits": 0, "rate": None, "codes": {}, "above": 0, "below": 0, "days": 0,
             "lowDays": 0, "score": None, "unscorable": 0}
    assert out == {**empty, "crypto": empty}


def test_track_stats_missing_or_wrong_key(tmp_path):
    assert ar.track_stats(tmp_path, {"GHEYMAT_PAYLOAD_KEY": KEY})["scored"] == 0
    write_track(tmp_path, {"GHEYMAT_PAYLOAD_KEY": KEY}, [{"date": "d", "codes": {"a": {"actual": 1, "hit": True}}}])
    other = base64.b64encode(bytes(32)).decode()
    assert ar.track_stats(tmp_path, {"GHEYMAT_PAYLOAD_KEY": other})["scored"] == 0


def scored(actual):
    return {"target": "2026-01-08", "low": 8, "high": 10, "actual": actual, "hit": 8 <= actual <= 10}


def test_track_stats_keeps_crypto_totals_apart(tmp_path):
    env = {"GHEYMAT_PAYLOAD_KEY": KEY}
    plain = [{"date": "2026-01-01", "codes": {"usd": scored(9)}},
             {"date": "2026-01-02", "codes": {"usd": scored(12)}}]
    mixed = [{"date": "2026-01-01", "codes": {"usd": scored(9), "btc": scored(20)}},
             {"date": "2026-01-02", "codes": {"usd": scored(12)}},
             {"date": "2026-01-03", "codes": {"btc": scored(9)}}]
    write_track(tmp_path / "plain", env, plain)
    write_track(tmp_path / "mixed", env, mixed)
    before = ar.track_stats(tmp_path / "plain", env)
    out = ar.track_stats(tmp_path / "mixed", env)
    crypto = out.pop("crypto")
    before.pop("crypto")
    assert out == before
    assert (crypto["scored"], crypto["hits"], crypto["above"], crypto["days"]) == (2, 1, 1, 2)
    assert list(crypto["codes"]) == ["btc"]


def test_track_stats_counts_what_is_not_scorable(tmp_path):
    env = {"GHEYMAT_PAYLOAD_KEY": KEY}

    def pending(target, **extra):
        return {"target": target, "low": 8, "high": 10, "actual": None, "hit": None, **extra}

    write_track(tmp_path, env, [
        {"date": "2026-01-01", "codes": {"usd": pending("2026-01-08"), "eur": pending("2026-01-08", final=True),
                                         "btc": pending("2026-01-08")}},
        {"date": "2026-01-20", "codes": {"usd": pending("2026-01-27"), "eur": pending("2026-01-13"),
                                         "gbp": pending("junk")}},
    ])
    out = ar.track_stats(tmp_path, env)
    assert out["unscorable"] == 2 and out["crypto"]["unscorable"] == 1
    assert out["scored"] == 0


def test_crypto_codes_are_not_shared_with_other_kinds():
    rows = json.loads((Path(ar.__file__).with_name("instruments.json")).read_text(encoding="utf-8"))
    crypto = {r["code"] for r in rows if r["kind"] == "crypto"}
    assert crypto and not crypto & {r["code"] for r in rows if r["kind"] != "crypto"}


def fake_live(monkeypatch, data):
    mod = types.SimpleNamespace(read=lambda d, k: data, derive_key=lambda env: b"k" * 32, FILE_NAME="live-close.bin")
    monkeypatch.setitem(sys.modules, "live_close", mod)


def test_live_closes_uses_frozen_interface(monkeypatch):
    fake_live(monkeypatch, {"2026-01-01": {"alpha": 1.0}})
    assert ar.live_closes("x", {}) == {"2026-01-01": {"alpha": 1.0}}
    monkeypatch.setitem(sys.modules, "live_close", types.SimpleNamespace(
        read=lambda d, k: 1 / 0, derive_key=lambda e: b"k", FILE_NAME="x"))
    assert ar.live_closes("x", {}) == {}


SWITCH_LINE = re.compile(r"report: switch=(PASS reason=all-conditions-met|PARTIAL|NA|FAIL reason="
                         r"(no-data|coverage-band|score-gain|low-bin|holdout|code-share))")


COUNTS = r"n=\d+ inside=\d+ above=\d+ below=\d+ score=(n/a|\d+\.\d+) width=(n/a|\d+\.\d+) days=\d+ shock_days=\d+"
ALLOWED = re.compile(
    r"report: codes=\d+ passing=\d+ quality_issues=\d+ live_scored=\d+ "
    r"live_inside=\d+ live_above=\d+ live_below=\d+ seconds=\d+ partial=(yes|no)|report: skipped \([a-z ]+\)|report not exported \(no key\)|"
    r"report: [a-z ]+ failed \(\w+\)|" + SWITCH_LINE.pattern
    + r"|report: range r\d " + COUNTS + r"|report: range-since r\d " + COUNTS
    + r"|report: range after-flat n=\d+ inside=\d+|report: range skipped=\d+|report: range partial"
    r"|report: checks quality_recent=\d+ archive_compared=\d+ archive_over1=\d+ archive_over3=\d+ "
    r"live_days=\d+ live_low_days=\d+|report: withheld( [a-z-]+=\d+)+"
    r"|report: deploys open_days=\d+ worst_gap_minutes=(none|\d+)"
    r"|report: agreement days=\d+ publishes=\d+ compared=\d+ clean_percent=(none|\d+\.\d)"
    r"|report: crypto codes=\d+ missing=\d+ unreadable=\d+ quality_issues=\d+ quality_recent=\d+ stale=\d+ short=\d+")


def daily_of(codes):
    return {"codes": {c: series([100000 + (i % 7) * 1111 for i in range(60)]) for c in codes}}


def stub_challenger(monkeypatch, watched=()):
    import gheymat_forecast as fc
    monkeypatch.setattr(fc, "CHALLENGER", "fhs2", raising=False)
    monkeypatch.setattr(fc, "WATCHED", watched, raising=False)
    monkeypatch.setattr(fc, "CHALLENGER_SINCE", date(2026, 2, 1), raising=False)


def stub_eval(monkeypatch, passing=True):
    monkeypatch.setattr(ar, "evaluate_code", lambda code, s, t, g: {
        "diag": {"coverage": 0.8, "weeks": 10}, "pass": passing, "reason": None, "compare": {}, "regime": None})
    import forecast_eval
    monkeypatch.setattr(forecast_eval, "switch_rows_many", lambda points, methods: dict.fromkeys(methods), raising=False)
    stub_challenger(monkeypatch)


def test_report_round_trip_and_clean_logs(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    fake_live(monkeypatch, {"2026-01-01": {"alpha": 123456.0}})
    monkeypatch.setattr(ar, "fetch_daily", lambda env, work, seconds=60: daily_of(["alpha", "beta"]))
    private = tmp_path / "owner.key"
    public = night_export.keygen(private)
    env = {"GHEYMAT_OWNER_PUBKEY": public, "GHEYMAT_PAYLOAD_KEY": KEY, "REPORT_OUT_DIR": str(tmp_path / "out"),
           "REPORT_FEED_DIR": str(tmp_path / "feed"), "GITHUB_OUTPUT": str(tmp_path / "o"),
           "GITHUB_REPOSITORY": "owner/repo"}
    logs = []
    assert ar.main([], env, CLOSED, logs.append, lambda: 0.0) == 0
    assert read_out(tmp_path / "o") == {"report": "true", "evaluated": "true"}
    sealed = (tmp_path / "out" / "report.bin").read_bytes()
    body = json.loads(night_export.decrypt_report(private.read_bytes(), sealed))
    assert set(body["codes"]) == {"alpha", "beta"}
    assert body["partial"] is False and body["archiveVsLive"]["compared"] == 1
    assert body["cryptoHistory"]["codes"] == {} and "btc" in body["cryptoHistory"]["missing"]
    assert "alpha" not in sealed.decode()
    text = "\n".join(logs)
    assert "alpha" not in text and "beta" not in text
    assert "http" not in text and "github.com" not in text
    assert not re.search(r"\d{4,}", "\n".join(line for line in logs if not line.startswith("report: range")))
    assert all(ALLOWED.fullmatch(line) for line in logs), logs
    assert set(body["range"]) == {"recent", "since", "afterFlat", "codes", "partial", "skipped"}
    assert sum(line.startswith("report: range r") for line in logs) == 4
    assert "report: checks quality_recent=0 archive_compared=1 archive_over1=1 archive_over3=1 live_days=0 live_low_days=0" in logs
    assert not any(line.startswith("report: withheld") for line in logs)
    assert "codes=2 passing=2 quality_issues=0 live_scored=0 live_inside=0 live_above=0 live_below=0" in text
    assert "partial=no" in text


def test_withheld_reasons_and_range_lines_stay_public_safe(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    reasons = {"alpha": "calibration-recent", "beta": "history", "gamma": "calibration-recent", "delta": None}
    monkeypatch.setattr(ar, "evaluate_code", lambda code, s, t, g: {
        "diag": {}, "pass": reasons[code] is None, "reason": reasons[code], "compare": {}, "regime": None})
    walk = random.Random(4)
    prices = [100000.0]
    for _ in range(1499):
        prices.append(prices[-1] * math.exp(walk.gauss(0, 0.01)))
    monkeypatch.setattr(ar, "fetch_daily", lambda env, work, seconds=60: {
        "codes": {c: series(prices, datetime(2022, 10, 14)) for c in reasons}})
    logs = []
    assert ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, logs.append, lambda: 0.0) == 0
    assert "report: withheld calibration-recent=2 history=1" in logs
    assert all(ALLOWED.fullmatch(line) for line in logs), logs
    first = next(line for line in logs if line.startswith("report: range r0 "))
    assert int(re.search(r"n=(\d+)", first)[1]) > 400
    assert not re.search(r"\d{4,}", "\n".join(line for line in logs if not line.startswith("report: range")))
    assert logs.index("report: withheld calibration-recent=2 history=1") == len(logs) - 1


def test_range_failure_logs_type_only(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    import range_eval
    monkeypatch.setattr(range_eval, "evaluate", lambda *a: 1 / 0)
    monkeypatch.setattr(ar, "fetch_daily", lambda env, work, seconds=60: daily_of(["alpha"]))
    private = tmp_path / "k"
    env = {"GHEYMAT_OWNER_PUBKEY": night_export.keygen(private), "REPORT_OUT_DIR": str(tmp_path / "out"),
           "GITHUB_OUTPUT": str(tmp_path / "o")}
    logs = []
    assert ar.run(env, CLOSED, logs.append, lambda: 0.0) == 0
    assert "report: range failed (ZeroDivisionError)" in logs
    body = json.loads(night_export.decrypt_report(private.read_bytes(), (tmp_path / "out" / "report.bin").read_bytes()))
    assert body["range"] is None and body["partial"] is False


def test_no_owner_key_computes_but_does_not_export(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    monkeypatch.setattr(ar, "fetch_daily", lambda env, work, seconds=60: daily_of(["alpha"]))
    env = {"REPORT_OUT_DIR": str(tmp_path / "out"), "GITHUB_OUTPUT": str(tmp_path / "o")}
    logs = []
    assert ar.run(env, CLOSED, logs.append, lambda: 0.0) == 0
    assert "report not exported (no key)" in logs
    assert not (tmp_path / "out").exists()
    assert read_out(tmp_path / "o") == {"report": "false", "evaluated": "true"}


def test_time_budget_marks_partial(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    monkeypatch.setattr(ar, "fetch_daily", lambda env, work, seconds=60: daily_of(["a", "b", "c", "d"]))
    ticks = iter(range(0, 10000, 75))
    private = tmp_path / "k"
    env = {"GHEYMAT_OWNER_PUBKEY": night_export.keygen(private), "REPORT_OUT_DIR": str(tmp_path / "out"),
           "GITHUB_OUTPUT": str(tmp_path / "o")}
    logs = []
    assert ar.run(env, CLOSED, logs.append, lambda: float(next(ticks))) == 0
    body = json.loads(night_export.decrypt_report(private.read_bytes(), (tmp_path / "out" / "report.bin").read_bytes()))
    assert body["partial"] is True and 0 < len(body["codes"]) < 4
    assert any("partial=yes" in line for line in logs)


def test_failures_leave_exit_code_zero(monkeypatch, tmp_path):
    env = {"GITHUB_OUTPUT": str(tmp_path / "o")}
    logs = []
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: 1 / 0)
    assert ar.main([], env, CLOSED, logs.append, lambda: 0.0) == 0
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha"]))
    monkeypatch.setattr(ar, "evaluate_code", lambda *a: 1 / 0)
    monkeypatch.setattr(ar, "build", lambda *a, **k: 1 / 0)
    assert ar.main([], env, CLOSED, logs.append, lambda: 0.0) == 0
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: (_ for _ in ()).throw(SystemExit("secret text")))
    assert ar.main([], env, CLOSED, logs.append, lambda: 0.0) == 0
    assert ar.main(["--check"], {"GITHUB_OUTPUT": str(tmp_path / "p")}, CLOSED, logs.append, lambda: 0.0) == 0
    assert all("secret" not in line for line in logs)


def test_code_failure_logs_type_only(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha"]))
    monkeypatch.setattr(ar, "evaluate_code", lambda *a: (_ for _ in ()).throw(ValueError("alpha 12345")))
    logs = []
    ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, logs.append, lambda: 0.0)
    assert "report: code evaluation failed (ValueError)" in logs
    assert all("12345" not in line for line in logs)


def test_evaluate_code_real_small_series():
    s = series([100 * (1 + 0.002 * ((i * 7) % 11 - 5)) + i * 0.1 for i in range(420)])
    today = datetime(2027, 2, 25).date()
    out = ar.evaluate_code("alpha", s, today, "2027-02-25T00:00:00Z")
    assert set(out) == {"diag", "pass", "reason", "compare", "regime"}
    json.dumps(out, default=str)


def test_invalid_owner_key_skips_before_any_work(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: pytest.fail("fetched"))
    logs = []
    env = {"GHEYMAT_OWNER_PUBKEY": "not-a-key", "GITHUB_OUTPUT": str(tmp_path / "o")}
    assert ar.run(env, CLOSED, logs.append, lambda: 0.0) == 0
    assert logs == ["report: skipped (invalid key)"]


def test_log_summary_carries_no_rate():
    assert "coverage=" not in pathlib.Path(ar.__file__).read_text(encoding="utf-8")


def switch_env(tmp_path):
    private = tmp_path / "k"
    return private, {"GHEYMAT_OWNER_PUBKEY": night_export.keygen(private), "REPORT_OUT_DIR": str(tmp_path / "out"),
                     "GITHUB_OUTPUT": str(tmp_path / "o")}


def read_body(private, tmp_path):
    return json.loads(night_export.decrypt_report(private.read_bytes(), (tmp_path / "out" / "report.bin").read_bytes()))


def stub_switch(monkeypatch, decision):
    import forecast_eval
    calls = []
    stub_challenger(monkeypatch)
    monkeypatch.setattr(forecast_eval, "switch_rows_many",
                        lambda points, methods: {m: [{"m": m}] for m in methods}, raising=False)
    monkeypatch.setattr(forecast_eval, "switch_stats",
                        lambda default, other, since=None: {"n": len(default), "since": since}, raising=False)

    def decide(default, candidate):
        calls.append((default, candidate))
        if isinstance(decision, Exception):
            raise decision
        return decision
    monkeypatch.setattr(forecast_eval, "switch_decision", decide)
    return calls


@pytest.mark.parametrize("switch,reason,line", [
    (True, "all-conditions-met", "report: switch=PASS reason=all-conditions-met"),
    (False, "no-data", "report: switch=FAIL reason=no-data"),
    (False, "coverage-band", "report: switch=FAIL reason=coverage-band"),
    (False, "score-gain", "report: switch=FAIL reason=score-gain"),
    (False, "low-bin", "report: switch=FAIL reason=low-bin"),
    (False, "holdout", "report: switch=FAIL reason=holdout"),
    (False, "code-share", "report: switch=FAIL reason=code-share"),
])
def test_switch_verdict_reaches_log_and_body(monkeypatch, tmp_path, switch, reason, line):
    stub_eval(monkeypatch)
    calls = stub_switch(monkeypatch, {"switch": switch, "reason": reason})
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha", "beta", "gamma"]))
    private, env = switch_env(tmp_path)
    logs = []
    assert ar.run(env, CLOSED, logs.append, lambda: 0.0) == 0
    assert [x for x in logs if x.startswith("report: switch")] == [line]
    assert SWITCH_LINE.fullmatch(line) and not re.search(r"\d", line)
    assert len(calls) == 1
    assert set(calls[0][0]) == {"alpha", "beta", "gamma"} and set(calls[0][1]) == {"alpha", "beta", "gamma"}
    assert calls[0][0]["alpha"] == [{"m": "fhs"}] and calls[0][1]["alpha"] == [{"m": "fhs2"}]
    body = read_body(private, tmp_path)
    assert body["switch"] == {"verdict": "PASS" if switch else "FAIL", "reason": reason, "pooled": 3,
                              "challenger": "fhs2", "since": "2026-02-01", "stats": {"n": 3, "since": "2026-02-01"},
                              "watched": {}, "watchedPartial": False}


def test_switch_unknown_reason_is_not_printed(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    stub_switch(monkeypatch, {"switch": False, "reason": "alpha 123456"})
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha"]))
    logs = []
    ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, logs.append, lambda: 0.0)
    assert "report: switch=NA" in logs
    assert all("123456" not in line and "alpha" not in line for line in logs)


def test_switch_partial_when_budget_runs_out(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    calls = stub_switch(monkeypatch, {"switch": True, "reason": "all-conditions-met"})
    import forecast_eval
    now = {"v": 0.0}

    def slow(points, methods):
        now["v"] += 200
        return {m: [{"m": m}] for m in methods}
    monkeypatch.setattr(forecast_eval, "switch_rows_many", slow, raising=False)
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["a", "b", "c"]))
    private, env = switch_env(tmp_path)
    logs = []
    assert ar.run(env, CLOSED, logs.append, lambda: now["v"]) == 0
    assert calls == []
    assert "report: switch=PARTIAL" in logs
    body = read_body(private, tmp_path)
    assert body["switch"]["verdict"] == "PARTIAL" and body["partial"] is False


def test_switch_partial_when_evaluation_partial(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    calls = stub_switch(monkeypatch, {"switch": True, "reason": "all-conditions-met"})
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["a", "b", "c", "d"]))
    ticks = iter(range(0, 10000, 75))
    private, env = switch_env(tmp_path)
    logs = []
    ar.run(env, CLOSED, logs.append, lambda: float(next(ticks)))
    assert calls == [] and "report: switch=PARTIAL" in logs


def test_switch_failure_gives_na_and_report_still_written(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    stub_switch(monkeypatch, ValueError("alpha 987654"))
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha", "beta"]))
    private, env = switch_env(tmp_path)
    logs = []
    assert ar.run(env, CLOSED, logs.append, lambda: 0.0) == 0
    assert "report: switch=NA" in logs
    assert read_out(tmp_path / "o") == {"report": "true", "evaluated": "true"}
    body = read_body(private, tmp_path)
    assert set(body["codes"]) == {"alpha", "beta"} and body["switch"]["verdict"] == "NA"
    assert any(line.startswith("report: codes=2 passing=2 quality_issues=0 live_scored=0 live_inside=0") for line in logs)
    assert all("987654" not in line for line in logs)


def test_switch_row_failure_gives_na(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    import forecast_eval
    stub_challenger(monkeypatch)
    monkeypatch.setattr(forecast_eval, "switch_rows_many", lambda p, m: 1 / 0, raising=False)
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha"]))
    logs = []
    assert ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, logs.append, lambda: 0.0) == 0
    assert "report: switch=NA" in logs


def test_switch_skips_codes_without_rows(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    calls = stub_switch(monkeypatch, {"switch": False, "reason": "no-data"})
    import forecast_eval
    monkeypatch.setattr(forecast_eval, "switch_rows_many", lambda p, ms: dict.fromkeys(ms), raising=False)
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha", "beta"]))
    logs = []
    ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, logs.append, lambda: 0.0)
    assert calls == [({}, {})]
    assert "report: switch=FAIL reason=no-data" in logs


def test_switch_inconsistent_pairing_is_na(monkeypatch, tmp_path):
    base = tmp_path
    for n, decision in enumerate(({"switch": True, "reason": "no-data"}, {"switch": False, "reason": "all-conditions-met"})):
        tmp_path = base / str(n)
        tmp_path.mkdir()
        stub_eval(monkeypatch)
        stub_switch(monkeypatch, decision)
        monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha"]))
        private, env = switch_env(tmp_path)
        logs = []
        ar.run(env, CLOSED, logs.append, lambda: 0.0)
        assert "report: switch=NA" in logs
        assert not any(x.startswith("report: switch=PASS") for x in logs)
        assert read_body(private, tmp_path)["switch"]["verdict"] == "NA"
    assert ar.switch_line({"verdict": "PASS", "reason": "no-data"}) == "report: switch=NA"


def test_switch_pools_only_codes_with_both_methods(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    calls = stub_switch(monkeypatch, {"switch": False, "reason": "no-data"})
    import forecast_eval
    seen = []

    def rows(points, methods):
        seen.append(methods)
        if len(seen) == 1:
            return {"fhs": [{"m": "fhs"}], "fhs2": None}
        return {m: [{"m": m}] for m in methods}
    monkeypatch.setattr(forecast_eval, "switch_rows_many", rows, raising=False)
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["alpha", "beta"]))
    private, env = switch_env(tmp_path)
    ar.run(env, CLOSED, lambda line: None, lambda: 0.0)
    assert len(calls) == 1
    assert len(calls[0][0]) == 1 and set(calls[0][0]) == set(calls[0][1])
    assert read_body(private, tmp_path)["switch"]["pooled"] == 1


def test_switch_partial_between_method_calls(monkeypatch, tmp_path):
    stub_eval(monkeypatch)
    calls = stub_switch(monkeypatch, {"switch": True, "reason": "all-conditions-met"})
    import forecast_eval
    now = {"v": 0.0}

    def rows(points, methods):
        now["v"] += 200
        return {m: [{"m": m}] for m in methods}
    monkeypatch.setattr(forecast_eval, "switch_rows_many", rows, raising=False)
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: daily_of(["a"]))
    logs = []
    ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, logs.append, lambda: now["v"])
    assert calls == [] and "report: switch=PARTIAL" in logs


NIGHT_SLOT_AT = datetime(2026, 11, 20, 17, 0, tzinfo=UTC).timestamp()


def test_report_skips_inside_and_just_before_night_slot(tmp_path):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o")}
    assert ar.check(env, NIGHT_SLOT_AT - 899, lambda *_: None, runner("0")) is True
    assert ar.check(env, NIGHT_SLOT_AT, lambda *_: None, runner("0")) is True
    assert ar.check(env, NIGHT_SLOT_AT + 299, lambda *_: None, runner("0")) is True


def test_report_runs_outside_night_slot_gap(tmp_path):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(tmp_path / "o")}
    assert ar.check(env, NIGHT_SLOT_AT - 901, lambda *_: None, runner("0")) is False
    assert ar.check(env, NIGHT_SLOT_AT + 300, lambda *_: None, runner("0")) is False


def test_night_gap_is_larger_than_day_gap():
    assert ar.NIGHT_GAP == 900
    assert ar.NIGHT_GAP > ar.MIN_OPEN_GAP


FRIDAY_NOON_AT = datetime(2026, 11, 20, 8, 30, tzinfo=UTC).timestamp()


def test_report_skips_around_friday_noon_slot():
    assert ar.window_too_close(FRIDAY_NOON_AT - 899) is True
    assert ar.window_too_close(FRIDAY_NOON_AT) is True
    assert ar.window_too_close(FRIDAY_NOON_AT + 299) is True
    assert ar.window_too_close(FRIDAY_NOON_AT - 901) is False
    assert ar.window_too_close(FRIDAY_NOON_AT + 300) is False


def test_report_judges_day_window_only_for_day_gap():
    morning = datetime(2026, 11, 21, 4, 30, tzinfo=UTC).timestamp()
    assert ar.window_too_close(morning - 301) is False
    assert ar.window_too_close(morning - 299) is True


def direct_switch(monkeypatch, watched=("w1", "w2"), decisions=None, rows=None, stats=None):
    import forecast_eval
    stub_challenger(monkeypatch, watched)
    seen = []
    decisions = decisions or {}

    def many(points, methods):
        seen.append(methods)
        if rows:
            return rows(methods)
        return {m: [{"m": m}] for m in methods}

    def decide(default, other):
        method = next(iter(other.values()))[0]["m"]
        outcome = decisions.get(method, {"switch": True, "reason": "all-conditions-met"})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(forecast_eval, "switch_rows_many", many, raising=False)
    monkeypatch.setattr(forecast_eval, "switch_decision", decide)
    monkeypatch.setattr(forecast_eval, "switch_stats",
                        lambda default, other, since=None: {"m": next(iter(other.values()))[0]["m"], "since": since},
                        raising=False)
    return seen


def run_switch(clock=lambda: 0.0, codes=("alpha", "beta"), partial=False):
    daily = daily_of(list(codes))
    return ar.switch_outcome(daily, list(codes), partial, clock, 0.0)


def test_switch_outcome_challenger_decides_and_watched_are_stored(monkeypatch):
    seen = direct_switch(monkeypatch, decisions={"fhs2": {"switch": True, "reason": "all-conditions-met"},
                                                 "w1": {"switch": False, "reason": "score-gain"},
                                                 "w2": {"switch": True, "reason": "all-conditions-met"}})
    out = run_switch()
    assert out["verdict"] == "PASS" and out["reason"] == "all-conditions-met" and out["pooled"] == 2
    assert out["challenger"] == "fhs2" and out["since"] == "2026-02-01"
    assert out["stats"] == {"m": "fhs2", "since": date(2026, 2, 1)}
    assert seen[:2] == [("fhs", "fhs2")] * 2
    assert out["watched"] == {
        "w1": {"verdict": "FAIL", "reason": "score-gain", "stats": {"m": "w1", "since": None}},
        "w2": {"verdict": "PASS", "reason": "all-conditions-met", "stats": {"m": "w2", "since": None}}}
    assert out["watchedPartial"] is False
    assert seen[2:] == [("w1",), ("w1",), ("w2",), ("w2",)]


def test_switch_outcome_challenger_fail_still_runs_watched(monkeypatch):
    direct_switch(monkeypatch, watched=("w1",), decisions={"fhs2": {"switch": False, "reason": "holdout"}})
    out = run_switch()
    assert out["verdict"] == "FAIL" and out["reason"] == "holdout" and set(out["watched"]) == {"w1"}


def test_switch_outcome_partial_and_na_keep_empty_watched(monkeypatch):
    seen = direct_switch(monkeypatch)
    out = run_switch(partial=True)
    assert out["verdict"] == "PARTIAL" and out["watched"] == {} and out["watchedPartial"] is False
    assert out["stats"] is None and seen == []
    direct_switch(monkeypatch, decisions={"fhs2": {"switch": True, "reason": "no-data"}})
    out = run_switch()
    assert out["verdict"] == "NA" and out["stats"] is None and out["watched"] == {}
    assert out["watchedPartial"] is False


def test_switch_outcome_budget_out_in_pass_one_is_partial(monkeypatch):
    now = {"v": 0.0}

    def rows(methods):
        now["v"] += 200
        return {m: [{"m": m}] for m in methods}
    direct_switch(monkeypatch, rows=rows)
    out = run_switch(clock=lambda: now["v"])
    assert out["verdict"] == "PARTIAL" and out["watched"] == {} and out["stats"] is None


def test_switch_outcome_budget_out_in_pass_two_keeps_verdict(monkeypatch):
    now = {"v": 0.0}

    def rows(methods):
        if methods == ("w2",):
            now["v"] += 200
        return {m: [{"m": m}] for m in methods}
    direct_switch(monkeypatch, rows=rows)
    out = run_switch(clock=lambda: now["v"])
    assert out["verdict"] == "PASS" and out["pooled"] == 2 and out["stats"]["m"] == "fhs2"
    assert set(out["watched"]) == {"w1"} and out["watchedPartial"] is True


def test_switch_outcome_exception_in_pass_two_keeps_verdict(monkeypatch):
    direct_switch(monkeypatch, decisions={"w1": ValueError("x")})
    out = run_switch()
    assert out["verdict"] == "PASS" and out["reason"] == "all-conditions-met" and out["pooled"] == 2
    assert out["stats"]["m"] == "fhs2" and set(out["watched"]) == {"w2"}


def test_switch_outcome_rows_exception_in_pass_two_keeps_verdict(monkeypatch):
    def rows(methods):
        if methods == ("w1",):
            raise ValueError("x")
        return {m: [{"m": m}] for m in methods}
    direct_switch(monkeypatch, rows=rows)
    out = run_switch()
    assert out["verdict"] == "PASS" and set(out["watched"]) == {"w2"} and out["watchedPartial"] is False


def test_switch_line_never_names_a_method(monkeypatch):
    direct_switch(monkeypatch)
    out = run_switch()
    line = ar.switch_line(out)
    assert line == "report: switch=PASS reason=all-conditions-met"
    for name in ("fhs", "fhs2", "w1", "w2", out["challenger"]):
        assert name not in line


def test_switch_outcome_runs_the_real_methods():
    import gheymat_forecast as fc

    def walk(seed):
        rng = random.Random(seed)
        day, price, out = date(2018, 1, 1), 50000.0, {}
        while day <= date(2026, 11, 1):
            if day.weekday() != fc.FRIDAY:
                price *= math.exp(rng.gauss(0.0, 0.02 if day.year > 2023 else 0.006))
                out[day.isoformat()] = [None, round(price, 2)]
            day += timedelta(days=1)
        return out

    daily = {"codes": {"alpha": walk(3), "beta": walk(4)}}
    out = ar.switch_outcome(daily, ["alpha", "beta"], False, lambda: 0.0, 0.0)
    assert out["verdict"] in ("PASS", "FAIL") and out["reason"] in ar.SWITCH_REASONS
    assert out["pooled"] == 2 and out["challenger"] == fc.CHALLENGER
    assert out["since"] == fc.CHALLENGER_SINCE.isoformat()
    assert set(out["watched"]) == set(fc.WATCHED) and out["watchedPartial"] is False
    assert json.loads(json.dumps(out)) == out
    assert SWITCH_LINE.fullmatch(ar.switch_line(out))


def points(prices, start=date(2026, 11, 1), step=1):
    return [{"date": (start + timedelta(days=i * step)).isoformat(), "price": p} for i, p in enumerate(prices)]


TODAY = date(2026, 11, 20)


def flags(code, quote, pts, rates=None):
    daily = {"codes": {"usd": {d: [r, r] for d, r in (rates or {}).items()}}}
    return ar.crypto_quality(code, quote, pts, daily, TODAY)


@pytest.mark.parametrize("prices,jumps", [([10, 13, 9.5], 0), ([10, 16], 1), ([10, 4.9], 1)])
def test_crypto_jump_threshold_is_wide_for_volatile_codes(prices, jumps):
    assert flags("aaa", "usd", points(prices))["jumps"] == jumps


def test_crypto_gap_is_strict_only_for_usd_quotes():
    pts = points([10, 11, 12], step=4)
    assert flags("aaa", "usd", pts)["gaps"] == 2
    assert flags("aaa", "toman", pts)["gaps"] == 0


def test_crypto_flat_run_limit_and_stable_exemption():
    assert flags("aaa", "usd", points([5] * 5))["flatRuns"] == 0
    assert flags("aaa", "usd", points([5] * 6))["flatRuns"] == 1
    assert flags("usdt", "toman", points([5] * 6))["flatRuns"] == 0
    assert flags("usdc", "usd", points([1.0] * 6))["flatRuns"] == 0


def test_stable_is_compared_with_the_dollar_rate():
    rates = {p["date"]: 100000 for p in points([0, 0])}
    assert flags("usdt", "toman", points([100500, 99800]), rates)["issues"] is False
    off = flags("usdt", "toman", points([100000, 95000]), rates)
    assert off["offPeg"] == 1 and off["issues"] and off["recentIssues"]


def test_crypto_stale_and_short():
    old = flags("aaa", "usd", points([10, 11], start=date(2026, 11, 1)))
    assert old["stale"] is True and old["short"] is True
    long = flags("aaa", "usd", points([10 + i % 3 for i in range(400)], start=date(2025, 10, 17)))
    assert long["stale"] is False and long["short"] is False


def crypto_run(monkeypatch, tmp_path, docs):
    stub_eval(monkeypatch)

    def fetch(env, work, seconds=60):
        for code, pts in docs.items():
            path = Path(work) / "pages" / "v1" / "history" / code
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"code": code, "points": pts}))
        return daily_of(["alpha"])
    monkeypatch.setattr(ar, "fetch_daily", fetch)
    logs = []
    assert ar.run({"GITHUB_OUTPUT": str(tmp_path / "o")}, CLOSED, logs.append, lambda: 0.0) == 0
    assert all(ALLOWED.fullmatch(line) for line in logs), logs
    return logs


def test_crypto_section_is_separate_and_counts_only(monkeypatch, tmp_path):
    logs = crypto_run(monkeypatch, tmp_path, {"btc": points([10, 30]), "eth": points([1000, 1001], TODAY)})
    total = sum(1 for i in json.loads((Path(ar.__file__).parent / "instruments.json").read_text())
                if i["kind"] == "crypto")
    assert f"report: crypto codes=2 missing={total - 2} unreadable=0 quality_issues=1 quality_recent=1 stale=1 short=2" in logs
    assert any(line.startswith("report: codes=1 passing=1 quality_issues=0 ") for line in logs)


def test_crypto_failure_keeps_the_main_report(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "crypto_history_scan", lambda *a: 1 / 0)
    logs = crypto_run(monkeypatch, tmp_path, {})
    assert "report: crypto history failed (ZeroDivisionError)" in logs
    assert any(line.startswith("report: codes=1 ") for line in logs)


def test_crypto_corrupt_document_is_unreadable_not_missing(monkeypatch, tmp_path):
    logs = crypto_run(monkeypatch, tmp_path, {"btc": points(["x", "y"], TODAY)})
    total = sum(1 for i in json.loads((Path(ar.__file__).parent / "instruments.json").read_text())
                if i["kind"] == "crypto")
    assert any(line.startswith(f"report: crypto codes=0 missing={total - 1} unreadable=1 ") for line in logs)


def test_crypto_unopenable_documents_are_unreadable_not_missing(monkeypatch, tmp_path):
    import gheymat_seal
    import verify_sealed
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", KEY)
    monkeypatch.setenv("GHEYMAT_SIGNING_KEY", KEY)
    sealer = gheymat_seal.Sealer.from_env()
    monkeypatch.setattr(verify_sealed, "PUBLIC_KEY_B64", gheymat_seal.b64(sealer.public_key.public_bytes_raw()))
    monkeypatch.delenv("GHEYMAT_SIGNING_KEY")
    other = gheymat_seal.Sealer(bytes(range(32)), gheymat_seal.Ed25519PrivateKey.generate())

    def put(relative, text):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def sealed(code, signer):
        logical = f"v1/history/{code}"
        put(sealer.opaque_path(logical), json.dumps(signer.seal(logical, {"code": code, "points": points([1, 2])})))

    sealed("btc", sealer)
    sealed("eth", other)
    put(sealer.opaque_path("v1/history/ton"), "{broken")
    put("v1/history/usdt", "{broken")

    out = ar.crypto_history_scan(tmp_path, {"codes": {}}, TODAY)
    assert set(out["codes"]) == {"btc"}
    assert sorted(out["unreadable"]) == ["eth", "ton", "usdt"]
    assert "sol" in out["missing"] and not set(out["missing"]) & {"btc", "eth", "ton", "usdt"}


STATE = base64.b64encode(bytes(range(1, 33))).decode()
WARNING = "::warning::state copy is behind the last one"


def log_bytes(records, key=STATE):
    return forecast_track._encrypt(headline_log.derive(base64.b64decode(key), forecast_track.INFO), records)


def days(*dates, codes=("usd", "eur")):
    return [{"date": d, "codes": {c: {} for c in codes}} for d in dates]


def copy_env(tmp_path, live=None, previous=None, state=STATE):
    for folder, name, raw in (("feed", forecast_track.FILE_NAME, live), ("prev", ar.COPY_FILE, previous)):
        if raw is not None:
            (tmp_path / folder).mkdir(exist_ok=True)
            (tmp_path / folder / name).write_bytes(raw)
    return {"GHEYMAT_STATE_KEY": state, "GHEYMAT_PAYLOAD_KEY": KEY, "REPORT_PREV_DIR": str(tmp_path / "prev"),
            "REPORT_OUT_DIR": str(tmp_path / "out"), "GITHUB_OUTPUT": str(tmp_path / "o")}


def run_copy(tmp_path, env):
    logs = []
    ar.copy_log(tmp_path / "feed", env, logs.append)
    copy = tmp_path / "out" / ar.COPY_FILE
    output = read_out(tmp_path / "o") if (tmp_path / "o").exists() else {}
    return logs, copy.read_bytes() if copy.exists() else None, output


def test_the_first_state_copy_is_the_log_unchanged(tmp_path):
    live = log_bytes(days("2026-01-01"))
    assert run_copy(tmp_path, copy_env(tmp_path, live)) == ([], live, {"copy": "true"})


@pytest.mark.parametrize("dates", [("2026-01-01", "2026-01-02"), ("2026-01-01", "2026-01-02", "2026-01-03")])
def test_a_log_that_has_not_lost_anything_is_copied_silently(tmp_path, dates):
    live = log_bytes(days(*dates))
    env = copy_env(tmp_path, live, log_bytes(days("2026-01-01", "2026-01-02")))
    assert run_copy(tmp_path, env) == ([], live, {"copy": "true"})


@pytest.mark.parametrize("live", [
    log_bytes(days("2026-01-02", "2026-01-03", "2026-01-04")),
    log_bytes(days("2026-01-01", "2026-01-02", codes=("usd",))),
    None,
    b"not a log",
], ids=["later-start", "fewer-entries", "missing", "unreadable"])
def test_a_log_behind_the_last_copy_warns_and_is_not_copied(tmp_path, live):
    env = copy_env(tmp_path, live, log_bytes(days("2026-01-01", "2026-01-02")))
    assert run_copy(tmp_path, env) == ([WARNING], None, {})


def test_an_unreadable_last_copy_warns_and_the_log_is_still_copied(tmp_path):
    live = log_bytes(days("2026-01-01"))
    env = copy_env(tmp_path, live, log_bytes(days("2026-01-01"), key=KEY))
    assert run_copy(tmp_path, env) == ([WARNING], live, {"copy": "true"})


@pytest.mark.parametrize("state,log_key", [("", KEY), ("not-a-key", STATE), (STATE, KEY)])
def test_nothing_is_copied_without_a_log_under_the_state_key(tmp_path, state, log_key):
    env = copy_env(tmp_path, log_bytes(days("2026-01-01"), key=log_key), state=state)
    assert run_copy(tmp_path, env) == ([], None, {})


def test_the_state_copy_does_not_depend_on_history(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: None)
    env = {**copy_env(tmp_path, log_bytes(days("2026-01-01"))), "REPORT_FEED_DIR": str(tmp_path / "feed")}
    assert ar.run(env, CLOSED, lambda *_: None, lambda: 0.0) == 0
    assert (tmp_path / "out" / ar.COPY_FILE).exists()
    assert read_out(tmp_path / "o") == {"copy": "true", "report": "false", "evaluated": "false"}


def test_no_state_copy_when_the_window_is_close(tmp_path):
    env = {**copy_env(tmp_path, log_bytes(days("2026-01-01"))), "REPORT_FEED_DIR": str(tmp_path / "feed")}
    assert ar.run(env, NEAR_OPEN, lambda *_: None, lambda: 0.0) == 0
    assert not (tmp_path / "out").exists()
