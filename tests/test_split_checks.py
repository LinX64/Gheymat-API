import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import accuracy_report as ar
import feed_guard
import split_checks as sc
from test_deploy_times import at
from test_live_first import mod
from test_publish_loop import STATE, make

PATH = f"{STATE}/{sc.FILE_NAME}"
OPEN_NOW = at(19, 10)
LIVE, PRIMARY = mod.LIVE_NAME, mod.PRIMARY_NAME
CODES = [f"c{n}" for n in range(6)]
INSTRUMENTS = [{"code": c, "kind": "currency", "unit": 1, "quote": "toman", "bonbast_key": c, "computed": False,
                "en": c, "fa": c, "flag": "x"} for c in CODES]


def side(name, sells):
    rows = [{"code": c, "kind": "currency", "quote": "toman", "buy": v, "sell": v, "price": None}
            for c, v in sells.items()]
    return {"source": name, "rates": rows}


def pair(live, primary=100):
    return [side(LIVE, dict(zip(CODES, live))), side(PRIMARY, {c: primary for c in CODES[:len(live)]})]


def checked(monkeypatch, capsys, results, state=None, last=None, live_first=True, now=OPEN_NOW):
    monkeypatch.setenv(sc.FLAG, "1")
    monkeypatch.setattr(feed_guard, "save_guard_state", lambda *args: True)
    rows = {c: {"sell": v} for c, v in (last or {}).items()}
    _, conflicts, held = mod.guard_results(results, rows, INSTRUMENTS, (None, state or {}), now, live_first, set())
    capsys.readouterr()
    mod.report_splits(results, conflicts, held)
    return sc.found(capsys.readouterr().out)


@pytest.mark.parametrize("live_first", [True, False])
@pytest.mark.parametrize("live,expected", [([101], False), ([105], False), ([106], True), ([400], True)])
def test_only_a_split_beyond_the_guard_limit_is_open(monkeypatch, capsys, live, expected, live_first):
    assert checked(monkeypatch, capsys, pair(live), live_first=live_first) == (True, expected)


@pytest.mark.parametrize("since", [0, 4000])
def test_a_split_stays_open_while_held_and_after_the_hold_ends(monkeypatch, capsys, since):
    state = {"c0": {"confirmed": 106, "split": [OPEN_NOW - since, OPEN_NOW]}}
    assert checked(monkeypatch, capsys, pair([106]), state=state) == (True, True)


def test_many_codes_drifting_apart_together_are_open(monkeypatch, capsys):
    assert checked(monkeypatch, capsys, pair([104] * 5)) == (True, True)
    assert checked(monkeypatch, capsys, pair([104] * 4)) == (True, False)


def test_one_source_alone_is_not_compared(monkeypatch, capsys):
    alone = [side(PRIMARY, {"c0": 100})]
    assert checked(monkeypatch, capsys, alone, last={"c0": 100}) == (False, False)
    assert checked(monkeypatch, capsys, [side(PRIMARY, {"c0": 1000})], last={"c0": 100}) == (False, True)


def test_nothing_is_printed_unless_the_loop_asks(monkeypatch, capsys):
    monkeypatch.delenv(sc.FLAG, raising=False)
    mod.report_splits(pair([101]), {}, set())
    assert capsys.readouterr().out == ""


def test_a_broken_check_never_stops_the_build(monkeypatch, capsys):
    monkeypatch.setenv(sc.FLAG, "1")
    mod.report_splits(None, {}, set())
    assert sc.found(capsys.readouterr().out) is None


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
    ("x", [1, 1, 0]), ("2026-12-20", [1, 1, 0]), ("2026-12-18", [1, 2, 0]), ("2026-12-18", [1, 1, 2]),
    ("2026-12-18", [0, 0, 0]), ("2026-12-18", [1, 1, -1]), ("2026-12-18", [1, True, 0]), ("2026-12-18", [1, 1]),
    ("2026-12-18", 5),
])
def test_a_bad_entry_is_dropped(day, counts):
    assert sc.summary(json.dumps({day: counts}), OPEN_NOW) == {}


def test_the_clean_share_is_rounded_down():
    days = {"a": {"publishes": 1000, "compared": 990, "open": 11}, "b": {"publishes": 1000, "compared": 1000, "open": 10}}
    assert sc.line(days) == "report: agreement days=2 publishes=2000 compared=1990 clean_percent=98.9"
    assert sc.line({}) == "report: agreement days=0 publishes=0 compared=0 clean_percent=none"


OPEN_LINE = sc.output_line(True, True)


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
    assert all(call[2][sc.FLAG] == "1" for call in env.calls if call[0] == "prices")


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
