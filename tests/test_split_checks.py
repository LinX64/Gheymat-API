import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import accuracy_report as ar
import split_checks as sc
from test_deploy_times import at
from test_live_first import mod
from test_publish_loop import STATE, make

PATH = f"{STATE}/{sc.FILE_NAME}"
OPEN_NOW = at(19, 10)
LIVE, PRIMARY = mod.LIVE_NAME, mod.PRIMARY_NAME
CODES = [f"c{n}" for n in range(6)]


def side(name, levels, field="sell"):
    rows = [{"code": c, "kind": "currency", "quote": "toman", "buy": None, "sell": None, "price": None, field: v}
            for c, v in levels.items()]
    return {"source": name, "rates": rows}


def pair(live, primary=100, field="sell"):
    return [side(LIVE, dict(zip(CODES, live)), field),
            side(PRIMARY, dict.fromkeys(CODES[:len(live)], primary), field)]


def checked(capsys, results):
    mod.report_splits(True, results)
    return sc.found(capsys.readouterr().out)


@pytest.mark.parametrize("field", ["sell", "price"])
@pytest.mark.parametrize("live,expected", [(101, False), (105, False), (106, True), (94, True), (400, True)])
def test_only_a_gap_beyond_the_guard_limit_is_open(capsys, live, expected, field):
    assert checked(capsys, pair([live], field=field)) == (True, expected)


def test_many_codes_drifting_apart_together_are_open(capsys):
    assert checked(capsys, pair([103] * 5)) == (True, True)
    assert checked(capsys, pair([104] * 4)) == (True, False)


@pytest.mark.parametrize("results", [
    [side(PRIMARY, {"c0": 1000})], [side(LIVE, {"c0": 1000})], [],
    [side(LIVE, {"c0": 1000}), side(PRIMARY, {"c1": 100})],
    [side(LIVE, {"c0": 0}), side(PRIMARY, {"c0": 100})],
])
def test_without_a_shared_row_nothing_is_compared_or_open(capsys, results):
    assert checked(capsys, results) == (False, False)


def test_nothing_is_printed_unless_the_loop_asks(capsys):
    mod.report_splits(False, pair([106]))
    assert capsys.readouterr().out == ""


def test_a_broken_check_never_stops_the_build_and_is_not_clean(capsys):
    assert checked(capsys, None) == (False, False)


@pytest.mark.parametrize("output", ["", "split check: compared=1", "x split check: compared=1 open=0"])
def test_only_a_whole_line_is_read(output):
    assert sc.found(output) is None
    assert sc.found(f"a\n{sc.output_line(True, False)}\nb") == (True, False)


def test_counts_add_up_by_tehran_day():
    text = sc.added("", at(19, 10), True, False)
    text = sc.added(text, at(19, 11), True, True)
    text = sc.added(text, at(20, 10), False, False)
    assert json.loads(text) == {"2026-12-19": [2, 2, 1], "2026-12-20": [1, 0, 0]}


def test_old_days_are_pruned_and_only_thirty_full_days_are_reported():
    text = json.dumps({"2026-11-19": [1, 1, 0], "2026-11-20": [1, 1, 0], "2026-11-23": [1, 1, 0],
                       "2026-11-24": [1, 1, 0], "2026-12-23": [1, 1, 0], "2026-12-24": [1, 1, 0]})
    assert list(json.loads(sc.added(text, at(24, 10), True, False))) == [
        "2026-11-20", "2026-11-23", "2026-11-24", "2026-12-23", "2026-12-24"]
    assert list(sc.summary(text, at(24, 10))) == ["2026-11-24", "2026-12-23"]


@pytest.mark.parametrize("text", ["", "nonsense", "[]", "null", "7", "[" * 100000])
def test_a_damaged_file_starts_empty(text):
    assert sc.summary(text, OPEN_NOW) == {}
    assert json.loads(sc.added(text, OPEN_NOW, True, False)) == {"2026-12-19": [1, 1, 0]}


@pytest.mark.parametrize("day,counts", [
    ("x", [1, 1, 0]), ("2026-12-20", [1, 1, 0]), ("2026-12-18", [1, 2, 0]), ("2026-12-18", [1, 1, 2]), ("2026-12-18", [1, 0, 1]),
    ("2026-12-18", [0, 0, 0]), ("2026-12-18", [1, 1, -1]), ("2026-12-18", [1, True, 0]), ("2026-12-18", [1, 1]),
    ("2026-12-18", 5),
])
def test_a_bad_entry_is_dropped(day, counts):
    assert sc.summary(json.dumps({day: counts}), OPEN_NOW) == {}


def test_the_clean_share_is_rounded_down():
    days = {"a": {"publishes": 1000, "compared": 990, "open": 11}, "b": {"publishes": 1000, "compared": 1000, "open": 10}}
    assert sc.line(days) == "report: agreement days=2 publishes=2000 compared=1990 clean_percent=98.4"
    assert sc.line({}) == "report: agreement days=0 publishes=0 compared=0 clean_percent=none"


OPEN_LINE = sc.output_line(True, True)


def test_a_day_of_pauses_after_a_split_gives_a_low_share():
    text = sc.added("", OPEN_NOW, True, True)
    text = sc.added(text, OPEN_NOW, True, False)
    for _ in range(98):
        text = sc.added(text, OPEN_NOW, False, False)
    assert sc.line(sc.summary(text, at(20, 1))) == "report: agreement days=1 publishes=100 compared=2 clean_percent=1.0"


def serve(line=OPEN_LINE, start=OPEN_NOW, **script):
    loop, env = make(10, GHEYMAT_STATE_DIR=STATE)
    env.t = start
    env.outputs["prices"] = line
    env.outputs["slow"] = sc.output_line(False, False)
    env.script.update(script)
    loop.serve()
    return env


def test_every_publish_in_open_hours_is_counted_once():
    env = serve()
    publishes = len(env.times("deploy"))
    assert publishes >= 3
    assert json.loads(env.files[PATH]) == {"2026-12-19": [publishes, publishes, publishes]}
    assert all("--split-check" in call[1] for call in env.calls if call[0] == "prices")


@pytest.mark.parametrize("change", [
    {"line": ""}, {"start": at(19, 20)}, {"deploy": 1, "push": 1},
])
def test_an_unchecked_closed_hours_or_failed_publish_is_not_counted(change):
    assert PATH not in serve(**change).files


def test_nothing_is_counted_without_a_state_folder():
    loop, env = make(10)
    env.t = OPEN_NOW
    env.outputs["prices"] = sc.output_line(True, False)
    assert loop.serve() == 0
    assert not any(path.endswith(sc.FILE_NAME) for path in env.files)


def test_a_failed_write_never_fails_a_publish():
    loop, env = make(10, GHEYMAT_STATE_DIR=STATE)
    env.t = OPEN_NOW
    env.outputs["prices"] = sc.output_line(True, False)
    write = env.write_text

    def refuse(path, text):
        if path == PATH:
            raise OSError("disk full")
        write(path, text)

    env.write_text = refuse
    assert loop.serve() == 0
    assert len(env.times("deploy")) >= 3
    assert sum("Agreement count could not be saved" in line for line in env.lines) == len(env.times("deploy"))


def test_the_report_reads_the_feed_state_and_logs_one_line(tmp_path):
    (tmp_path / sc.FILE_NAME).write_text(json.dumps({"2026-12-19": [200, 200, 1]}))
    logs = []
    assert list(sc.report(tmp_path, at(20, 1), logs.append)) == ["2026-12-19"]
    assert logs == ["report: agreement days=1 publishes=200 compared=200 clean_percent=99.5"]


def test_a_failed_report_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(sc, "summary", lambda *args: 1 / 0)
    logs = []
    assert sc.report(tmp_path, OPEN_NOW, logs.append) == {}
    assert logs == ["report: agreement failed (ZeroDivisionError)"]


def test_the_nightly_report_logs_the_line(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: None)
    logs = []
    env = {"REPORT_FEED_DIR": str(tmp_path), "REPORT_PREV_DIR": str(tmp_path / "prev")}
    assert ar.run(env, at(25, 20), logs.append, lambda: 0.0) == 0
    assert "report: agreement days=0 publishes=0 compared=0 clean_percent=none" in logs
