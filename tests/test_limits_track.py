import base64
import importlib.util
import pathlib
import sys
from datetime import date, timedelta

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import headline_log


def load():
    spec = importlib.util.spec_from_file_location("forecast_track", TOOLS / "forecast_track.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ft = load()
MASTER = bytes(range(32))
NEWER = bytes(range(1, 33))
ENV = {"GHEYMAT_PAYLOAD_KEY": base64.b64encode(MASTER).decode()}
ROTATED = {**ENV, "GHEYMAT_STATE_KEY": base64.b64encode(NEWER).decode()}
KEY = headline_log.derive(MASTER, ft.INFO)
NAME = "forecast-log.bin"
BACKUP = NAME + ".corrupt"
BASIS = "2026-11-08"
TARGET = "2026-11-15"


def write(path, records):
    path.write_bytes(ft._encrypt(KEY, records))


def opened(root, env=ENV, logs=None):
    return ft.open_state(root, [].append if logs is None else logs.append, env)


def blank():
    return {"records": {}, "changed": False, "dead": False}


def held(target=TARGET, low=90.0, high=110.0, actual=None):
    return {"target": target, "low": low, "likely": 100.0, "high": high,
            "actual": actual, "actualDate": None, "hit": None}


def state_with(basis, item):
    return {**blank(), "records": {basis: {"date": basis, "codes": {"usd": item}}}}


def series(*pairs):
    return ft.fc.Series(ft.fc.clean_series([{"date": d, "price": p} for d, p in pairs]))


def row(day, **changes):
    return {"basisDate": day, "target": TARGET, "likely": 100.0, "low": 90.0, "high": 110.0,
            "actual": 100.0, "hit": True, **changes}


def doc(code="azadi", basis="2026-01-03", target="2026-01-10"):
    return {"code": code, "basis": {"date": basis, "price": 100.0}, "target": target,
            "low": 90.0, "likely": 100.0, "high": 110.0}


def test_a_new_process_warns_about_a_missing_key(tmp_path):
    logs = []
    assert load().open_state(tmp_path, logs.append, {}) is None
    assert logs == ["ai: track off (no key)"]


def test_sealed_bytes_are_sorted_compact_and_unescaped():
    sealed = ft._encrypt(KEY, [{"date": "é", "a": 1}])
    assert headline_log.unseal(KEY, sealed) == '[{"a":1,"date":"é"}]'.encode()


@pytest.mark.parametrize("data", [{}, {"date": "x"}, [1], [{"date": 5}], [{"date": "d"}, {}]])
def test_only_a_list_of_dated_records_is_read(data):
    with pytest.raises(ValueError):
        ft._decrypt(KEY, ft._encrypt(KEY, data))


def test_dated_records_are_read_back():
    assert ft._decrypt(KEY, ft._encrypt(KEY, [{"date": "d"}])) == [{"date": "d"}]


def test_an_empty_root_opens_clean_and_silent(tmp_path):
    logs = []
    state = opened(tmp_path, logs=logs)
    flags = (state["changed"], state["dead"], state["drop_plain"], state["drop_backup"])
    assert flags == (False, False, False, False)
    assert (state["records"], state["loaded"], logs) == ({}, 0, [])


def test_a_current_log_reopens_unchanged(tmp_path):
    write(tmp_path / NAME, [{"date": "d", "codes": {}}])
    state = opened(tmp_path)
    assert (state["changed"], state["drop_backup"], state["drop_plain"]) == (False, False, False)


def test_a_log_under_the_older_key_is_marked_for_rewrite(tmp_path):
    write(tmp_path / NAME, [{"date": "d", "codes": {}}])
    assert opened(tmp_path, ROTATED)["changed"] is True


def test_a_restored_backup_is_taken_exactly_as_saved(tmp_path):
    record = {"date": "d", "coins": {"azadi": {"hit": True}}}
    (tmp_path / NAME).write_bytes(b"bad")
    write(tmp_path / BACKUP, [record])
    state = opened(tmp_path)
    assert state["records"] == {"d": record}
    assert (state["changed"], state["drop_backup"]) == (True, True)


def test_a_first_unreadable_log_keeps_its_backup_after_a_write(tmp_path):
    (tmp_path / NAME).write_bytes(b"bad")
    state = opened(tmp_path)
    assert state["drop_backup"] is False
    ft.record_forecast(state, doc())
    assert ft.flush(state) is True
    assert (tmp_path / BACKUP).read_bytes() == b"bad"


def test_a_lone_backup_is_left_alone(tmp_path):
    write(tmp_path / BACKUP, [{"date": "d"}])
    state = opened(tmp_path)
    ft.record_forecast(state, doc())
    assert ft.flush(state) is True
    assert (tmp_path / BACKUP).exists()


@pytest.mark.parametrize(("text", "expected"), [
    ('{"date": "d"}', {}),
    ('[1, {"date": 5}, {"x": 1}, {"date": "d"}]', {"d": {"date": "d"}}),
])
def test_a_plain_leftover_keeps_only_dated_records(tmp_path, text, expected):
    folder = tmp_path / "archive"
    folder.mkdir()
    (folder / "forecast-log.json").write_text(text, encoding="utf-8")
    state = opened(tmp_path)
    assert state["records"] == expected
    assert (state["changed"], state["drop_plain"]) == (True, True)
    assert ft.flush(state) is True
    assert (state["changed"], state["drop_plain"]) == (False, False)


@pytest.mark.parametrize("changes", [
    {"extra": 1}, {"basisDate": 5}, {"target": None}, {"likely": "1"}, {"low": None}, {"high": "x"},
    {"actual": None}, {"hit": 1},
])
def test_a_malformed_past_row_is_dropped(changes):
    assert ft.previous_track({"track": [row(BASIS, **changes)]}) == []


def test_a_row_missing_a_field_is_dropped():
    short = row(BASIS)
    del short["hit"]
    assert ft.previous_track({"track": [short, "x"]}) == []


def test_past_rows_come_back_newest_first():
    rows = [row("2026-01-01"), row("2026-03-01"), row("2026-02-01")]
    kept = ft.previous_track({"track": rows})
    assert [r["basisDate"] for r in kept] == ["2026-03-01", "2026-02-01", "2026-01-01"]


def test_a_week_keeps_its_first_row_and_skips_undated_ones():
    first, again = row(BASIS, actual=1.0), row(BASIS, actual=2.0)
    assert ft.weekly([row("junk"), first, again]) == [first]


@pytest.mark.parametrize(("basis", "item"), [
    ("junk", held()), (BASIS, held(target="junk")), (BASIS, held(low=None)), (BASIS, held(high=None)), (BASIS, 5),
])
def test_an_entry_that_cannot_be_judged_is_left_alone(basis, item):
    state = state_with(basis, item)
    ft.resolve_pending(state, "usd", series((BASIS, 100.0), (TARGET, 100.0)))
    assert state["records"][basis]["codes"]["usd"] == item and state["changed"] is False


def test_an_empty_series_scores_nothing():
    state = state_with(BASIS, held())
    ft.resolve_pending(state, "usd", series())
    assert state["changed"] is False


def test_the_basis_close_never_counts_as_the_outcome():
    state = state_with("2026-11-13", held())
    ft.resolve_pending(state, "usd", series(("2026-11-13", 100.0), ("2026-11-16", 120.0)))
    assert state["records"]["2026-11-13"]["codes"]["usd"] == held()


@pytest.mark.parametrize(("close", "hit"), [(89.9, False), (90.0, True), (110.0, True), (110.1, False)])
def test_both_edges_of_the_range_count_as_inside(close, hit):
    state = state_with(BASIS, held())
    ft.resolve_pending(state, "usd", series((BASIS, 100.0), (TARGET, close)))
    assert state["records"][BASIS]["codes"]["usd"]["hit"] is hit


def test_own_rows_are_scored_ones_newest_first():
    state = state_with("2026-11-01", held(actual=1.0) | {"hit": True})
    state["records"][BASIS] = {"date": BASIS, "codes": {"usd": held(actual=2.0) | {"hit": False}}}
    state["records"]["2026-11-09"] = {"date": "2026-11-09", "codes": {"usd": held()}}
    state["records"]["2026-11-10"] = {"date": "2026-11-10", "codes": {}}
    assert [r["basisDate"] for r in ft.own_track(state, "usd")] == [BASIS, "2026-11-01"]


def test_a_failure_is_reported_once_and_stops_the_log():
    state, logs = blank(), []
    ft._skip(state, OSError(), logs.append)
    assert logs == ["ai: track skipped: OSError"]
    ft._skip(state, OSError(), logs.append)
    assert logs == ["ai: track skipped: OSError"] and state["dead"] is True


@pytest.mark.parametrize("item", [held(actual=1.0), held(target=5), held(target="2026-11-16")])
def test_only_an_open_entry_that_has_matured_is_due(item):
    assert ft._due({"codes": {"usd": item}}, "usd", TARGET) is False


def test_an_entry_is_due_on_its_target_day():
    assert ft._due({"codes": {"usd": held()}}, "usd", TARGET) is True


def test_a_stopped_log_takes_no_new_entry_and_adds_no_row():
    state = state_with(BASIS, held(actual=1.0) | {"hit": True})
    state["dead"] = True
    assert ft.build_track(state, "usd", [], None) == []
    ft.record_forecast(state, doc("eur"))
    assert list(state["records"]) == [BASIS] and state["changed"] is False


@pytest.mark.parametrize("coins", [None, {"azadi": 5}])
def test_a_broken_coin_record_is_not_counted(coins):
    state = {**blank(), "records": {"d": {"coins": coins}}}
    assert ft.coin_scores(state)["azadi"] == {"sealed": 0, "scored": 0, "inside": 0}


def test_sealing_a_week_answers_true_once_then_false():
    state = blank()
    assert ft.seal_week(state, doc(), "2026-01-09T23:00:00Z") is True
    assert state["changed"] is True
    assert ft.seal_week(state, doc(), "2026-01-09T23:00:00Z") is False


@pytest.mark.parametrize(("state", "item", "when"), [
    (None, doc(), "2026-01-03T00:00:00Z"),
    ({**blank(), "dead": True}, doc(), "2026-01-03T00:00:00Z"),
    (blank(), doc(), "2026-01-10T00:00:00Z"),
    (blank(), doc(basis="junk"), "2026-01-03T00:00:00Z"),
    (blank(), {}, "2026-01-03T00:00:00Z"),
])
def test_a_refused_seal_answers_false(state, item, when):
    assert ft.seal_week(state, item, when, [].append) is False


@pytest.mark.parametrize("state", [None, {**blank(), "dead": True}])
def test_no_coin_is_sealed_without_a_working_log(state):
    logs = []
    assert ft.seal_coins(state, {}, date(2026, 1, 3), "2026-01-03T00:00:00Z", logs.append) == {}
    assert logs == []


def test_each_coin_without_a_close_is_withheld_with_its_reason():
    withheld = ft.seal_coins(blank(), {}, date(2026, 1, 3), "2026-01-03T00:00:00Z", [].append)
    assert withheld == dict.fromkeys(ft.fc.COINS, "no-recorded-close")


def test_a_coin_forecast_gets_all_points_and_is_sealed(monkeypatch):
    points = [{"date": "2026-01-03", "price": 100.0}]
    seen = {}

    def fake(code, given, *_):
        seen[code] = given
        return (doc(), None) if code == "azadi" else (None, "why")

    monkeypatch.setattr(ft.fc, "coin_forecast", fake)
    state, logs = blank(), []
    withheld = ft.seal_coins(state, {"azadi": points}, date(2026, 1, 3), "2026-01-03T00:00:00Z", logs.append)
    assert seen["azadi"] == points and "azadi" not in withheld and len(withheld) == 4
    assert "ai: sealed azadi: 0/0 inside, 1 sealed" in logs


def test_a_write_creates_missing_folders_and_reaches_the_disk(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr(ft.archive_store.os, "fsync", synced.append)
    state = opened(tmp_path / "a" / "b")
    ft.record_forecast(state, doc())
    assert ft.flush(state) is True
    assert len(synced) == 1 and (tmp_path / "a" / "b" / NAME).exists()


def test_a_log_of_the_same_size_is_written(tmp_path):
    write(tmp_path / NAME, [{"date": "d", "codes": {}}])
    state = opened(tmp_path)
    state["changed"] = True
    assert ft.flush(state) is True


def test_nothing_to_write_answers_false(tmp_path):
    assert ft.flush(None) is False
    assert ft.flush(opened(tmp_path)) is False
    assert ft.flush({**blank(), "dead": True, "changed": True}) is False


def test_a_backup_already_gone_is_not_an_error(tmp_path):
    (tmp_path / NAME).write_bytes(b"bad")
    write(tmp_path / BACKUP, [{"date": "d"}])
    state, logs = opened(tmp_path), []
    (tmp_path / BACKUP).unlink()
    assert ft.flush(state, logs.append) is True
    assert logs == [] and state["drop_backup"] is False


def test_a_week_starts_on_saturday():
    saturday = date(2026, 11, 7)
    days = [saturday + timedelta(days=i) for i in (-1, 0, 6, 7)]
    assert [ft._week_of(d.isoformat()) for d in days] == [
        saturday - timedelta(days=7), saturday, saturday, saturday + timedelta(days=7)]
