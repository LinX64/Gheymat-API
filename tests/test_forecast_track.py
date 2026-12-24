import base64
import importlib.util
import json
import pathlib
import sys
from datetime import date, timedelta

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("forecast_track", TOOLS / "forecast_track.py")
ft = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ft)
import accuracy_report as ar
import headline_log

MASTER = bytes(range(32))
KEY_B64 = base64.b64encode(MASTER).decode()
OTHER_B64 = base64.b64encode(bytes(range(1, 33))).decode()
LOG_FILE = "forecast-log.bin"
BASIS = "2026-11-08"
TARGET = "2026-11-15"


@pytest.fixture(autouse=True)
def key_env(monkeypatch):
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", KEY_B64)
    monkeypatch.setattr(ft, "_warned", False)


def read_log(root, master=MASTER):
    key = headline_log.derive(master, ft.INFO)
    return ft._decrypt(key, (pathlib.Path(root) / LOG_FILE).read_bytes())


def write_log(root, records, master=MASTER):
    (pathlib.Path(root) / LOG_FILE).write_bytes(ft._encrypt(headline_log.derive(master, ft.INFO), records))


def make_doc(code="usd", basis=BASIS, low=90.0, likely=100.0, high=110.0):
    target = (date.fromisoformat(basis) + timedelta(days=7)).isoformat()
    return {"code": code, "basis": {"date": basis, "price": likely}, "target": target,
            "low": low, "likely": likely, "high": high}


def series_of(*pairs):
    points = [{"date": d, "price": p} for d, p in pairs]
    return ft.fc.Series(ft.fc.clean_series(points))


def entry(day, actual=100.0, hit=True):
    target = (date.fromisoformat(day) + timedelta(days=7)).isoformat()
    return {"basisDate": day, "target": target, "likely": 100.0, "low": 90.0, "high": 110.0,
            "actual": actual, "hit": hit}


def fresh_state(tmp_path):
    state = ft.open_state(tmp_path, lambda *_: None)
    assert state is not None
    return state


def logged(state, code="usd", day=BASIS):
    return state["records"][day]["codes"][code]


def test_open_state_without_root_is_none():
    assert ft.open_state(None) is None


def test_first_write_wins_on_a_same_basis_rebuild(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc(likely=100.0))
    ft.record_forecast(state, make_doc(low=80.0, likely=95.0, high=120.0))
    assert (logged(state)["low"], logged(state)["likely"], logged(state)["high"]) == (90.0, 100.0, 110.0)
    assert ft.flush(state) is True
    saved = read_log(tmp_path)
    assert len(saved) == 1 and saved[0]["codes"]["usd"]["likely"] == 100.0


def test_another_code_joins_an_existing_basis_day(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc("usd"))
    ft.record_forecast(state, make_doc("eur", likely=200.0, low=180.0, high=220.0))
    assert sorted(state["records"][BASIS]["codes"]) == ["eur", "usd"]
    assert logged(state, "usd")["likely"] == 100.0


def test_resolves_on_the_target_close_and_computes_hit(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), (TARGET, 105.0), ("2026-11-16", 120.0)))
    e = logged(state)
    assert (e["actual"], e["actualDate"], e["hit"]) == (105.0, TARGET, True)
    state2 = fresh_state(tmp_path / "other")
    ft.record_forecast(state2, make_doc())
    ft.resolve_pending(state2, "usd", series_of((BASIS, 100.0), (TARGET, 111.0)))
    assert logged(state2)["hit"] is False


def test_resolves_inside_the_slack_window(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), ("2026-11-14", 108.0), ("2026-11-16", 120.0)))
    e = logged(state)
    assert (e["actual"], e["actualDate"], e["hit"]) == (108.0, "2026-11-14", True)


def test_waits_while_no_close_reaches_the_target(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    state["changed"] = False
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), ("2026-11-14", 108.0)))
    assert logged(state)["actual"] is None and not logged(state).get("final") and state["changed"] is False


def test_no_close_in_the_slack_window_is_finalised_and_never_retried(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), ("2026-11-09", 101.0), ("2026-11-22", 120.0)))
    e = logged(state)
    assert e["actual"] is None and e["hit"] is None and e["actualDate"] is None and e["final"] is True
    state["changed"] = False
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), (TARGET, 105.0), ("2026-11-22", 120.0)))
    assert logged(state)["actual"] is None and state["changed"] is False
    assert ft.own_track(state, "usd") == []


def test_restated_history_never_changes_a_resolved_entry(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), (TARGET, 105.0), ("2026-11-16", 120.0)))
    before = json.loads(json.dumps(state["records"]))
    track_before = ft.own_track(state, "usd")
    state["changed"] = False
    restated = series_of((BASIS, 100.0), (TARGET, 50.0), ("2026-11-16", 120.0))
    ft.resolve_pending(state, "usd", restated)
    assert state["records"] == before and state["changed"] is False
    assert ft.own_track(state, "usd") == track_before
    assert track_before == [entry(BASIS, 105.0, True)]


def test_corrupt_archive_keeps_the_previous_track(tmp_path):
    (tmp_path / LOG_FILE).write_bytes(b"not a valid log")
    logs = []
    state = ft.open_state(tmp_path, logs.append)
    previous = {"track": [entry("2026-11-01"), entry("2026-10-25", 95.0)]}
    track = ft.build_track(state, "usd", [{"date": BASIS, "price": 100.0}], previous, logs.append)
    assert track == [entry("2026-11-01"), entry("2026-10-25", 95.0)]
    ft.record_forecast(state, make_doc())
    assert ft.flush(state, logs.append) is True
    assert (tmp_path / (LOG_FILE + ".corrupt")).read_bytes() == b"not a valid log"
    assert len(read_log(tmp_path)) == 1


def resolved(state, day, actual=100.0, code="usd"):
    target = (date.fromisoformat(day) + timedelta(days=7)).isoformat()
    state["records"][day] = {"date": day, "codes": {code: {
        "target": target, "low": 90.0, "likely": 100.0, "high": 110.0,
        "actual": actual, "actualDate": target, "hit": True}}}


def test_track_shape_order_and_cap(tmp_path):
    state = fresh_state(tmp_path)
    first = date(2025, 10, 4)
    for i in range(15 * 7):
        day = first + timedelta(days=i)
        if day.weekday() != 4:
            resolved(state, day.isoformat(), 100.0 + i)
    state["records"]["2026-02-01"] = {"date": "2026-02-01", "codes": {"usd": {
        "target": "2026-02-08", "low": 90.0, "likely": 100.0, "high": 110.0,
        "actual": None, "actualDate": None, "hit": None}}}
    track = ft.build_track(state, "usd", [{"date": "2026-02-01", "price": 100.0}], None)
    assert len(track) == 12
    assert [t["basisDate"] for t in track] == sorted((t["basisDate"] for t in track), reverse=True)
    assert all(date.fromisoformat(t["basisDate"]).weekday() == 5 for t in track)
    assert track[0]["basisDate"] == "2026-01-10" and track[-1]["basisDate"] == "2025-10-25"
    assert all(list(t) == list(ft.TRACK_KEYS) for t in track)
    assert track[0] == {"basisDate": "2026-01-10", "target": "2026-01-17", "likely": 100.0, "low": 90.0,
                        "high": 110.0, "actual": 198.0, "hit": True}


def test_one_entry_per_saturday_to_friday_week():
    days = ["2026-11-27", "2026-11-26", "2026-11-24", "2026-11-23", "2026-11-22", "2026-11-21", "2026-11-20"]
    assert [t["basisDate"] for t in ft.weekly([entry(d) for d in days])] == ["2026-11-21", "2026-11-20"]


def test_a_withheld_saturday_falls_to_the_next_day_of_its_week():
    days = ["2026-11-25", "2026-11-23", "2026-11-17", "2026-11-15"]
    assert [t["basisDate"] for t in ft.weekly([entry(d) for d in days])] == ["2026-11-23", "2026-11-15"]


def test_a_published_week_entry_never_changes_as_the_week_resolves(tmp_path):
    state = fresh_state(tmp_path)
    resolved(state, "2026-11-21", 101.0)
    resolved(state, "2026-11-28", 102.0)
    before = ft.build_track(state, "usd", [{"date": "2026-12-05", "price": 100.0}], None)
    for i, day in enumerate(("2026-11-29", "2026-11-30", "2026-12-01")):
        resolved(state, day, 110.0 + i)
    after = ft.build_track(state, "usd", [{"date": "2026-12-08", "price": 100.0}], {"track": before})
    assert after == before
    assert [t["basisDate"] for t in after] == ["2026-11-28", "2026-11-21"]


def test_the_daily_track_of_the_previous_document_becomes_weekly(tmp_path):
    previous = {"track": [entry(d) for d in ("2026-11-26", "2026-11-25", "2026-11-24", "2026-11-23")]}
    assert [t["basisDate"] for t in ft.build_track(None, "usd", [], previous)] == ["2026-11-23"]
    state = fresh_state(tmp_path)
    resolved(state, "2026-11-22")
    track = ft.build_track(state, "usd", [{"date": "2026-12-01", "price": 100.0}], previous)
    assert [t["basisDate"] for t in track] == ["2026-11-22"]


def test_published_values_win_over_the_archive_in_the_merge(tmp_path):
    state = fresh_state(tmp_path)
    state["records"]["2026-01-01"] = {"date": "2026-01-01", "codes": {"usd": {
        "target": "2026-01-08", "low": 90.0, "likely": 100.0, "high": 110.0,
        "actual": 105.0, "actualDate": "2026-01-08", "hit": True}}}
    previous = {"track": [entry("2026-01-01", 99.0), entry("2025-12-25", 97.0)]}
    track = ft.build_track(state, "usd", [{"date": "2026-01-02", "price": 100.0}], previous)
    assert [(t["basisDate"], t["actual"]) for t in track] == [("2026-01-01", 99.0), ("2025-12-25", 97.0)]


def test_without_state_the_previous_track_is_kept():
    previous = {"track": [entry("2026-01-01"), {"junk": 1}]}
    assert ft.build_track(None, "usd", [], previous) == [entry("2026-01-01")]
    assert ft.build_track(None, "usd", [], None) == []
    ft.record_forecast(None, make_doc())
    assert ft.flush(None) is False


def test_an_exception_is_scoped_to_its_code_and_falls_back(tmp_path, monkeypatch):
    state = fresh_state(tmp_path)
    logs = []

    def boom(*_args):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(ft, "resolve_pending", boom)
    previous = {"track": [entry("2026-01-01")]}
    assert ft.build_track(state, "usd", [{"date": BASIS, "price": 100.0}], previous, logs.append) == [entry("2026-01-01")]
    assert ft.build_track(state, "eur", [{"date": BASIS, "price": 100.0}], previous, logs.append) == [entry("2026-01-01")]
    ft.record_forecast(state, make_doc(), logs.append)
    assert logs == ["ai: track skipped: RuntimeError"] * 2
    assert state["dead"] is False
    assert ft.flush(state, logs.append) is True
    assert (tmp_path / LOG_FILE).exists()


def test_flush_writes_only_when_something_changed(tmp_path, monkeypatch):
    calls = []
    real = ft._write_atomic
    monkeypatch.setattr(ft, "_write_atomic", lambda *a, **k: calls.append(1) or real(*a, **k))
    state = fresh_state(tmp_path)
    assert ft.flush(state) is False and calls == []
    ft.record_forecast(state, make_doc())
    assert ft.flush(state) is True and len(calls) == 1
    assert ft.flush(state) is False and len(calls) == 1


def test_file_on_disk_is_ciphertext(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc("usd", likely=123456.0, low=111111.0, high=134567.0))
    assert ft.flush(state) is True
    raw = (tmp_path / LOG_FILE).read_bytes()
    raw.decode("ascii")
    with pytest.raises(ValueError):
        json.loads(raw)
    decoded = base64.b64decode(raw, validate=True)
    for needle in (b"123456", b"111111", b'"usd"', BASIS.encode()):
        assert needle not in raw and needle not in decoded
    assert not (tmp_path / "archive").exists()


def test_round_trip_across_a_reopen(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc("usd"))
    ft.record_forecast(state, make_doc("eur", likely=200.0, low=180.0, high=220.0))
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), (TARGET, 105.0)))
    assert ft.flush(state) is True
    again = fresh_state(tmp_path)
    assert again["loaded"] == 1 and again["records"] == state["records"]
    assert ft.own_track(again, "usd") == [entry(BASIS, 105.0, True)]


@pytest.mark.parametrize("value", [None, "", "%%%", base64.b64encode(b"short").decode()])
def test_no_usable_key_turns_the_log_off_and_keeps_the_previous_track(tmp_path, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY")
    else:
        monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", value)
    logs = []
    assert ft.open_state(tmp_path, logs.append) is None
    assert ft.open_state(tmp_path, logs.append) is None
    assert logs == ["ai: track off (no key)"]
    previous = {"track": [entry("2026-11-01")]}
    assert ft.build_track(None, "usd", [], previous) == [entry("2026-11-01")]
    assert not (tmp_path / LOG_FILE).exists()


def test_explicit_env_overrides_the_process_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY")
    assert ft.open_state(tmp_path, lambda *_: None, {"GHEYMAT_PAYLOAD_KEY": KEY_B64}) is not None


def test_wrong_key_is_backed_up_as_ciphertext_and_never_shrinks_the_track(tmp_path):
    write_log(tmp_path, [{"date": "2026-10-01", "codes": {"usd": {"target": "2026-10-08", "likely": 77777.0}}}],
              master=bytes(range(1, 33)))
    original = (tmp_path / LOG_FILE).read_bytes()
    logs = []
    state = ft.open_state(tmp_path, logs.append)
    assert state["records"] == {} and state["loaded"] == 0
    previous = {"track": [entry("2026-11-01"), entry("2026-10-25", 95.0)]}
    assert ft.build_track(state, "usd", [{"date": BASIS, "price": 100.0}], previous) == previous["track"]
    assert (tmp_path / (LOG_FILE + ".corrupt")).read_bytes() == original
    assert b"77777" not in original and logs == ["ai: track log unreadable, starting empty"]
    ft.record_forecast(state, make_doc())
    assert ft.flush(state) is True
    assert [r["date"] for r in read_log(tmp_path)] == [BASIS]
    assert (tmp_path / (LOG_FILE + ".corrupt")).read_bytes() == original


def test_a_log_that_is_not_a_list_of_records_is_treated_as_corrupt(tmp_path):
    (tmp_path / LOG_FILE).write_bytes(ft._encrypt(headline_log.derive(MASTER, ft.INFO), {"date": "x"}))
    state = ft.open_state(tmp_path, lambda *_: None)
    assert state["records"] == {}
    assert (tmp_path / (LOG_FILE + ".corrupt")).exists()


def test_atomic_write_leaves_no_temp_file(tmp_path, monkeypatch):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    assert ft.flush(state) is True
    assert sorted(p.name for p in tmp_path.iterdir()) == [LOG_FILE]
    ft.record_forecast(state, make_doc("eur"))

    def boom(*_a):
        raise OSError("disk")
    monkeypatch.setattr(ft.archive_store.os, "replace", boom)
    before = (tmp_path / LOG_FILE).read_bytes()
    assert ft.flush(state, lambda *_: None) is False
    assert sorted(p.name for p in tmp_path.iterdir()) == [LOG_FILE]
    assert (tmp_path / LOG_FILE).read_bytes() == before


def test_refuses_to_write_fewer_records_than_were_loaded(tmp_path):
    write_log(tmp_path, [{"date": "2026-10-01", "codes": {}}, {"date": "2026-10-02", "codes": {}}])
    before = (tmp_path / LOG_FILE).read_bytes()
    state = fresh_state(tmp_path)
    assert state["loaded"] == 2
    del state["records"]["2026-10-01"]
    state["changed"] = True
    logs = []
    assert ft.flush(state, logs.append) is False
    assert logs == ["ai: track log kept (refusing to shrink)"]
    assert (tmp_path / LOG_FILE).read_bytes() == before


def test_plain_leftover_is_imported_then_deleted(tmp_path):
    folder = tmp_path / "archive"
    folder.mkdir()
    record = {"date": "2026-10-01", "codes": {"usd": {"target": "2026-10-08", "low": 1.0, "likely": 2.0,
                                                      "high": 3.0, "actual": None, "actualDate": None, "hit": None}}}
    (folder / "forecast-log.json").write_text(json.dumps([record]), encoding="utf-8")
    (folder / "forecast-log.json.corrupt").write_text("old", encoding="utf-8")
    state = fresh_state(tmp_path)
    assert state["records"] == {"2026-10-01": record} and state["changed"] is True
    assert ft.flush(state) is True
    assert read_log(tmp_path) == [record]
    assert not (folder / "forecast-log.json").exists() and not (folder / "forecast-log.json.corrupt").exists()


def test_plain_leftover_is_dropped_without_import_when_the_encrypted_log_exists(tmp_path):
    write_log(tmp_path, [{"date": "2026-10-05", "codes": {}}])
    folder = tmp_path / "archive"
    folder.mkdir()
    (folder / "forecast-log.json").write_text(json.dumps([{"date": "2026-10-01", "codes": {}}]), encoding="utf-8")
    state = fresh_state(tmp_path)
    assert list(state["records"]) == ["2026-10-05"]
    assert not (folder / "forecast-log.json").exists()


def test_failed_plain_deletion_is_logged_and_does_not_block(tmp_path, monkeypatch):
    write_log(tmp_path, [])
    folder = tmp_path / "archive"
    folder.mkdir()
    (folder / "forecast-log.json").write_text("[]", encoding="utf-8")

    def boom(self, missing_ok=False):
        raise OSError("busy")
    monkeypatch.setattr(pathlib.Path, "unlink", boom)
    logs = []
    assert ft.open_state(tmp_path, logs.append) is not None
    assert logs and all(m == "ai: track cleanup incomplete" for m in logs)


def test_nonce_differs_between_two_writes_of_the_same_content(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    assert ft.flush(state) is True
    first = base64.b64decode((tmp_path / LOG_FILE).read_bytes())
    state["changed"] = True
    assert ft.flush(state) is True
    second = base64.b64decode((tmp_path / LOG_FILE).read_bytes())
    assert first[:12] != second[:12] and first != second
    assert read_log(tmp_path) == [state["records"][BASIS]]


def test_unreadable_log_file_skips_the_track_for_this_run(tmp_path, monkeypatch):
    write_log(tmp_path, [{"date": "2026-10-01", "codes": {}}])
    real = ft.Path.read_bytes

    def boom(self):
        if self.name == LOG_FILE:
            raise OSError("io")
        return real(self)
    monkeypatch.setattr(ft.Path, "read_bytes", boom)
    assert ft.open_state(tmp_path, lambda *_: None) is None


def test_failed_backup_skips_the_track_for_this_run(tmp_path, monkeypatch):
    (tmp_path / LOG_FILE).write_bytes(b"not a valid log")
    real = ft.Path.open

    def boom(self, *args, **kwargs):
        if self.name.endswith(".corrupt"):
            raise OSError("io")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(ft.Path, "open", boom)
    assert ft.open_state(tmp_path, lambda *_: None) is None
    assert (tmp_path / LOG_FILE).read_bytes() == b"not a valid log"


def test_stray_plain_corrupt_file_is_removed_when_the_encrypted_log_exists(tmp_path):
    write_log(tmp_path, [{"date": "2026-10-05", "codes": {}}])
    folder = tmp_path / "archive"
    folder.mkdir()
    (folder / "forecast-log.json.corrupt").write_text("old", encoding="utf-8")
    fresh_state(tmp_path)
    assert not (folder / "forecast-log.json.corrupt").exists()


def test_a_run_with_the_wrong_key_never_costs_the_real_log(tmp_path, monkeypatch):
    real_records = [{"date": "2026-10-01", "codes": {"usd": {"target": "2026-10-08", "likely": 1.0}}}]
    write_log(tmp_path, real_records)
    original = (tmp_path / LOG_FILE).read_bytes()
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", OTHER_B64)
    state = ft.open_state(tmp_path, lambda *_: None)
    ft.record_forecast(state, make_doc())
    assert ft.flush(state) is True
    assert (tmp_path / (LOG_FILE + ".corrupt")).read_bytes() == original
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", KEY_B64)
    logs = []
    state = ft.open_state(tmp_path, logs.append)
    assert [r["date"] for r in state["records"].values()] == ["2026-10-01"] and state["loaded"] == 1
    assert logs == ["ai: track log restored from backup"]
    assert (tmp_path / (LOG_FILE + ".corrupt")).read_bytes() == original
    assert ft.flush(state) is True
    assert not (tmp_path / (LOG_FILE + ".corrupt")).exists()
    assert [r["date"] for r in read_log(tmp_path)] == ["2026-10-01"]


def test_an_existing_backup_is_never_overwritten(tmp_path):
    (tmp_path / LOG_FILE).write_bytes(b"second bad file")
    (tmp_path / (LOG_FILE + ".corrupt")).write_bytes(b"first bad file")
    logs = []
    assert ft.open_state(tmp_path, logs.append) is None
    assert (tmp_path / (LOG_FILE + ".corrupt")).read_bytes() == b"first bad file"
    assert (tmp_path / LOG_FILE).read_bytes() == b"second bad file"
    assert logs == ["ai: track log unreadable, skipped"]


def test_an_unreadable_plain_leftover_is_kept_and_the_run_skipped(tmp_path, monkeypatch):
    folder = tmp_path / "archive"
    folder.mkdir()
    plain = folder / "forecast-log.json"
    plain.write_text(json.dumps([{"date": "2026-10-01", "codes": {}}]), encoding="utf-8")
    real = ft.Path.read_bytes

    def boom(self):
        if self.name == "forecast-log.json":
            raise OSError("io")
        return real(self)
    monkeypatch.setattr(ft.Path, "read_bytes", boom)
    assert ft.open_state(tmp_path, lambda *_: None) is None
    assert plain.exists() and not (tmp_path / LOG_FILE).exists()


def test_a_plain_leftover_that_is_not_json_is_dropped(tmp_path):
    folder = tmp_path / "archive"
    folder.mkdir()
    (folder / "forecast-log.json").write_text("{broken", encoding="utf-8")
    state = ft.open_state(tmp_path, lambda *_: None)
    assert state["records"] == {} and state["changed"] is True
    assert ft.flush(state) is True
    assert not (folder / "forecast-log.json").exists() and read_log(tmp_path) == []


def daily_previous(weeks):
    first = date(2026, 1, 3)
    days = [first + timedelta(days=i) for i in range(weeks * 7) if (first + timedelta(days=i)).weekday() != 4]
    return {"track": [entry(d.isoformat()) for d in reversed(days)]}


def test_a_dead_log_still_publishes_a_weekly_capped_track(tmp_path):
    state = fresh_state(tmp_path)
    state["dead"] = True
    track = ft.build_track(state, "usd", [], daily_previous(15))
    assert len(track) == 12 and all(date.fromisoformat(t["basisDate"]).weekday() == 5 for t in track)


def test_a_failing_code_still_publishes_a_weekly_capped_track(tmp_path, monkeypatch):
    state = fresh_state(tmp_path)

    def boom(*_args):
        raise RuntimeError("x")
    monkeypatch.setattr(ft, "resolve_pending", boom)
    track = ft.build_track(state, "usd", [{"date": "2026-04-20", "price": 100.0}], daily_previous(15), lambda *_: None)
    assert len(track) == 12 and all(date.fromisoformat(t["basisDate"]).weekday() == 5 for t in track)


def points_of(*pairs):
    return [{"date": d, "price": p} for d, p in pairs]


def test_a_missing_close_is_waited_for(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    state["changed"] = False
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), ("2026-11-17", 120.0)))
    assert logged(state)["actual"] is None and not logged(state).get("final") and state["changed"] is False
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), (TARGET, 105.0), ("2026-11-17", 120.0)))
    assert logged(state)["actual"] == 105.0 and state["changed"] is True


def test_finalised_only_seven_days_after_the_target(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), ("2026-11-21", 120.0)))
    assert not logged(state).get("final")
    ft.resolve_pending(state, "usd", series_of((BASIS, 100.0), ("2026-11-22", 120.0)))
    assert logged(state)["final"] is True


def test_score_code_scores_a_due_entry(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    state["changed"] = False
    ft.score_code(state, "usd", points_of((BASIS, 100.0), (TARGET, 105.0)))
    assert logged(state)["actual"] == 105.0 and state["changed"] is True


def test_score_code_builds_nothing_when_nothing_is_due(tmp_path, monkeypatch):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    state["records"]["2026-11-01"] = {"date": "2026-11-01", "codes": None}
    built, logs = [], []
    monkeypatch.setattr(ft.fc, "Series", lambda *a: built.append(a))
    ft.score_code(state, "usd", points_of((BASIS, 100.0), ("2026-11-14", 105.0)), logs.append)
    ft.score_code(state, "eur", points_of((TARGET, 105.0)), logs.append)
    ft.score_code(state, "usd", [], logs.append)
    ft.score_code(None, "usd", points_of((TARGET, 105.0)), logs.append)
    state["dead"] = True
    ft.score_code(state, "usd", points_of((TARGET, 105.0)), logs.append)
    assert built == [] and logs == []


def test_score_code_swallows_a_failure_with_one_line(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, make_doc())
    logs = []
    ft.score_code(state, "usd", points_of((TARGET, "x")), logs.append)
    assert logs == ["ai: track skipped: TypeError"] and state["dead"] is False


def test_basis_price_and_method_survive_a_reopen(tmp_path):
    state = fresh_state(tmp_path)
    ft.record_forecast(state, {**make_doc(), "method": "m1"})
    ft.record_forecast(state, make_doc("eur"))
    assert ft.flush(state) is True
    again = fresh_state(tmp_path)
    assert (logged(again)["basis"], logged(again)["method"]) == (100.0, "m1")
    assert logged(again, "eur")["method"] is None
    ft.resolve_pending(again, "usd", series_of((BASIS, 100.0), (TARGET, 105.0)))
    assert [tuple(item) for item in ft.own_track(again, "usd")] == [ft.TRACK_KEYS]


def test_a_record_without_basis_and_method_still_loads_and_scores(tmp_path):
    write_log(tmp_path, [{"date": BASIS, "codes": {"usd": {
        "target": TARGET, "low": 90.0, "likely": 100.0, "high": 110.0,
        "actual": None, "actualDate": None, "hit": None}}}])
    state = fresh_state(tmp_path)
    ft.score_code(state, "usd", points_of((BASIS, 100.0), (TARGET, 105.0)))
    assert ft.own_track(state, "usd") == [entry(BASIS, 105.0, True)]


STATE_ENV = {"GHEYMAT_STATE_KEY": OTHER_B64}
STATE_MASTER = bytes(range(1, 33))


def pending(basis):
    target = (date.fromisoformat(basis) + timedelta(days=7)).isoformat()
    return {"date": basis, "codes": {"usd": {"target": target, "low": 90.0, "likely": 100.0, "high": 110.0,
                                             "actual": None, "actualDate": None, "hit": None}}}


def state_copy(folder, records, master=STATE_MASTER):
    feed = folder / "feed"
    feed.mkdir(parents=True)
    write_log(feed, records, master)
    env = {"GHEYMAT_STATE_KEY": base64.b64encode(master).decode(), "REPORT_OUT_DIR": str(folder / "out"),
           "REPORT_PREV_DIR": str(folder / "none")}
    ar.copy_log(feed, env, lambda *_: None)
    return (folder / "out" / ar.COPY_FILE).read_bytes()


def reopen(root):
    return ft.open_state(root, lambda *_: None, STATE_ENV)


def test_a_state_copy_replaces_a_missing_log(tmp_path):
    records = [pending("2026-11-01"), pending(BASIS)]
    (tmp_path / LOG_FILE).write_bytes(state_copy(tmp_path / "copy", records))
    assert list(reopen(tmp_path)["records"].values()) == records


def test_a_state_copy_is_merged_into_a_shrunk_log(tmp_path):
    copy = state_copy(tmp_path / "copy", [pending("2026-11-01"), pending(BASIS)])
    root = tmp_path / "root"
    root.mkdir()
    write_log(root, [pending("2026-11-09")], STATE_MASTER)
    (root / (LOG_FILE + ".corrupt")).write_bytes(copy)
    state = reopen(root)
    assert sorted(state["records"]) == ["2026-11-01", BASIS, "2026-11-09"]
    assert ft.flush(state) is True
    assert not (root / (LOG_FILE + ".corrupt")).exists()
    (tmp_path / "prev").mkdir()
    (tmp_path / "prev" / ar.COPY_FILE).write_bytes(copy)
    logs = []
    ar.copy_log(root, {**STATE_ENV, "REPORT_PREV_DIR": str(tmp_path / "prev"),
                       "REPORT_OUT_DIR": str(tmp_path / "out")}, logs.append)
    assert logs == [] and (tmp_path / "out" / ar.COPY_FILE).exists()


def test_a_state_copy_under_another_key_leaves_the_log_alone(tmp_path):
    copy = state_copy(tmp_path / "copy", [pending("2026-11-01")], MASTER)
    root = tmp_path / "root"
    root.mkdir()
    write_log(root, [pending(BASIS)], STATE_MASTER)
    (root / (LOG_FILE + ".corrupt")).write_bytes(copy)
    assert list(reopen(root)["records"]) == [BASIS]


def test_an_entry_pending_in_the_copy_is_scored_again(tmp_path):
    copy = state_copy(tmp_path / "copy", [pending(BASIS)])
    root = tmp_path / "root"
    root.mkdir()
    done = pending(BASIS)
    done["codes"]["usd"].update(actual=105.0, actualDate=TARGET, hit=True)
    write_log(root, [done], STATE_MASTER)
    (root / (LOG_FILE + ".corrupt")).write_bytes(copy)
    state = reopen(root)
    assert logged(state)["actual"] is None
    ft.score_code(state, "usd", points_of((BASIS, 100.0), (TARGET, 105.0)))
    assert logged(state)["actual"] == 105.0 and logged(state)["hit"] is True


def coin_doc(basis="2026-01-03", target="2026-01-10", low=90.0):
    return {"code": "azadi", "basis": {"date": basis, "price": 100.0}, "target": target,
            "low": low, "likely": 100.0, "high": 110.0, "method": "m"}


def coin_state():
    return {"records": {}, "changed": False, "dead": False}


def test_coin_week_is_sealed_once_and_never_rewritten():
    state = coin_state()
    assert ft.seal_week(state, coin_doc(), "2026-01-03T10:00:00Z")
    assert not ft.seal_week(state, coin_doc(low=1.0), "2026-01-03T11:00:00Z")
    assert not ft.seal_week(state, coin_doc(basis="2026-01-05", target="2026-01-12"), "2026-01-05T10:00:00Z")
    assert state["records"]["2026-01-03"]["coins"]["azadi"]["low"] == 90.0
    assert list(state["records"]) == ["2026-01-03"]


def test_coin_seal_is_refused_after_the_target_day():
    assert not ft.seal_week(coin_state(), coin_doc(), "2026-01-10T00:00:00Z")


def test_backfill_points_never_score_a_coin_seal():
    state = coin_state()
    ft.seal_week(state, coin_doc(), "2026-01-03T10:00:00Z")
    old = [{"date": "2026-01-10", "price": 100.0, "backfill": True}]
    day = ft.date(2026, 1, 11)
    ft.seal_coins(state, {"azadi": old}, day, "2026-01-11T00:00:00Z", log=lambda *_: None)
    assert ft.coin_scores(state)["azadi"] == {"sealed": 1, "scored": 0, "inside": 0}
    ft.seal_coins(state, {"azadi": [{"date": "2026-01-10", "price": 100.0}]}, day,
                              "2026-01-11T00:00:00Z", log=lambda *_: None)
    assert ft.coin_scores(state)["azadi"] == {"sealed": 1, "scored": 1, "inside": 1}


def test_currency_record_keeps_a_coin_seal_on_the_same_day():
    state = coin_state()
    ft.seal_week(state, coin_doc(), "2026-01-03T10:00:00Z")
    ft.record_forecast(state, {**coin_doc(), "code": "usd"})
    record = state["records"]["2026-01-03"]
    assert set(record["codes"]) == {"usd"} and set(record["coins"]) == {"azadi"}
