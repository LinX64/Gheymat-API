import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import accuracy_report as ar
import deploy_times as dt
from test_publish_loop import STATE, T0, make

TEHRAN = timezone(timedelta(hours=3, minutes=30))
PATH = f"{STATE}/{dt.FILE_NAME}"


def at(day, hour, minute=0, second=0):
    return int(datetime(2026, 12, day, hour, minute, second, tzinfo=TEHRAN).timestamp())


def saved(since, deploys):
    return json.dumps({"since": since, "deploys": deploys})


def every(day, step, end=17):
    return list(range(at(day, 8), at(day, end) + 1, step))


def test_each_open_day_is_measured_from_opening_to_closing():
    text = saved(at(19, 7), [at(19, 7, 30), *every(19, 300), at(19, 22)])
    days = dt.summary(text, at(20, 17))
    assert days == {
        "2026-12-19": {"deploys": 109, "longestGapSeconds": 300, "gapsOverLimit": 0},
        "2026-12-20": {"deploys": 0, "longestGapSeconds": 32400, "gapsOverLimit": 1},
    }
    assert dt.line(days) == "report: deploys open_days=2 worst_gap_minutes=540"


def test_only_a_gap_over_ten_minutes_counts_at_both_ends():
    moments = [at(19, 8, 10), at(19, 8, 20, 1), *range(at(19, 8, 30), at(19, 16, 40), 600)]
    day = dt.summary(saved(at(19, 7), moments), at(19, 17))["2026-12-19"]
    assert day["gapsOverLimit"] == 2
    assert day["longestGapSeconds"] == 1800


def test_the_worst_gap_is_rounded_up_to_whole_minutes():
    days = {"d": {"longestGapSeconds": 601}}
    assert dt.line(days) == "report: deploys open_days=1 worst_gap_minutes=11"
    assert dt.line({}) == "report: deploys open_days=0 worst_gap_minutes=none"


def test_thursday_closes_early_friday_is_closed_and_a_running_day_waits():
    text = saved(at(24, 7), every(24, 600, end=13))
    assert dt.summary(text, at(24, 12, 59)) == {}
    days = dt.summary(text, at(25, 20))
    assert list(days) == ["2026-12-24"]
    assert days["2026-12-24"] == {"deploys": 31, "longestGapSeconds": 600, "gapsOverLimit": 0}


def test_a_day_that_opened_before_tracking_started_is_left_out():
    days = dt.summary(saved(at(19, 8, 1), [at(19, 8, 1)]), at(20, 18))
    assert list(days) == ["2026-12-20"]


def test_only_the_last_thirty_days_are_reported():
    now = at(24, 18)
    days = dt.summary(saved(now - 39 * 86400, []), now)
    assert min(days) == "2026-11-24"
    assert max(days) == "2026-12-24"
    assert len(days) == 27


@pytest.mark.parametrize("text", [
    "", "nonsense", "[]", "{}", "null", '{"since": "x", "deploys": []}', '{"since": true, "deploys": []}',
    '{"since": 5, "deploys": 7}', "[" * 100000,
])
def test_a_damaged_file_starts_empty(text):
    assert dt.summary(text, at(20, 18)) == {}
    assert json.loads(dt.added(text, T0)) == {"since": T0, "deploys": [T0]}


def test_bad_and_future_stamps_are_dropped():
    text = saved(5, [10, "11", True, 12.5, -1, T0 + 1])
    assert json.loads(dt.added(text, T0)) == {"since": 5, "deploys": [10, T0]}


def test_old_stamps_are_pruned_and_the_start_moves_with_them():
    now = 100 * 86400
    edge = now - dt.KEEP_SECONDS
    found = json.loads(dt.added(saved(10, [edge - 1, edge]), now))
    assert found == {"since": edge, "deploys": [edge, now]}


def serve_with_state(minutes=10, **script):
    loop, env = make(minutes, GHEYMAT_STATE_DIR=STATE)
    env.script.update(script)
    return env, loop.serve()


def test_unchanged_prices_still_deploy_and_every_deploy_is_recorded():
    env, code = serve_with_state()
    deploys = env.times("deploy")
    assert code == 0 and len(deploys) >= 3
    assert json.loads(env.files[PATH])["deploys"] == deploys


def test_a_failed_deploy_is_not_recorded():
    env, _ = serve_with_state(deploy=1)
    assert env.counts["deploy"] >= 1
    assert PATH not in env.files


def test_nothing_is_recorded_without_a_state_folder():
    loop, env = make(10)
    assert loop.serve() == 0
    assert not any(path.endswith(dt.FILE_NAME) for path in env.files)


def test_a_failed_write_never_fails_a_publish():
    loop, env = make(10, GHEYMAT_STATE_DIR=STATE)
    write = env.write_text

    def refuse(path, text):
        if path == PATH:
            raise OSError("disk full")
        write(path, text)

    env.write_text = refuse
    assert loop.serve() == 0
    assert len(env.times("deploy")) >= 3
    assert sum("Deploy time could not be saved" in line for line in env.lines) == len(env.times("deploy"))


def test_the_report_reads_the_feed_state_and_logs_one_line(tmp_path):
    (tmp_path / dt.FILE_NAME).write_text(saved(at(19, 7), every(19, 300)))
    logs = []
    assert list(dt.report(tmp_path, at(19, 18), logs.append)) == ["2026-12-19"]
    assert logs == ["report: deploys open_days=1 worst_gap_minutes=5"]


def test_the_line_is_logged_even_when_the_history_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(ar, "fetch_daily", lambda *a, **k: None)
    logs = []
    env = {"REPORT_FEED_DIR": str(tmp_path), "REPORT_PREV_DIR": str(tmp_path / "prev")}
    assert ar.run(env, at(25, 20), logs.append, lambda: 0.0) == 0
    assert "report: deploys open_days=0 worst_gap_minutes=none" in logs
