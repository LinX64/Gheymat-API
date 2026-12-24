import base64
import json
import math
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import accuracy_report as ar
import forecast_learner as fl
import forecast_track as ft
import gheymat_forecast as fc
import headline_log

KEY = base64.b64encode(bytes(range(32))).decode()
PUBLISH = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
FIRST = fl.SINCE
BASIS = FIRST.isoformat()
TUESDAY_NIGHT = datetime(2026, 12, 29, 17, 5, tzinfo=timezone.utc)
CODES = ("usd", "eur", "sek")
EQUAL = {part: {name: 0.25 for name in fl.EXPERTS} for part in fl.PARTS}
SHADOW = {"low": 80.0, "likely": 99.0, "high": 120.0}
UNUSED = "learner: the weekly forecast was not used this week"
GOOD, WIDE = [95.0, 100.0, 105.0], [50.0, 90.0, 150.0]


def day(weeks):
    return (FIRST + timedelta(weeks=weeks)).isoformat()


def day_after(days):
    return (FIRST + timedelta(days=days)).isoformat()


def default(basis=100.0, start=BASIS, **more):
    target = (date.fromisoformat(start) + timedelta(days=7)).isoformat()
    return {"target": target, "low": 90.0, "likely": 101.0, "high": 110.0, "basis": basis, "method": "m",
            "actual": None, "actualDate": None, "hit": None, **more}


def row(actual=100.0, code="usd", **experts):
    return {"code": code, "basis": 100.0, "actual": actual, "experts": experts}


def week(index, rows, waiting=False):
    return {day(index): {"target": day(index + 1), "rows": rows, "waiting": waiting}}


def prices(last=100.0, days=700, end=BASIS):
    end = date.fromisoformat(end)
    return {(end - timedelta(days=i)).isoformat(): [None, last * math.exp(0.02 * math.sin(i * i))] for i in range(days)}


DAILY = {"codes": {code: prices() for code in CODES}}


@pytest.fixture
def env(tmp_path):
    values = {"GHEYMAT_PAYLOAD_KEY": KEY, "GHEYMAT_STATE_DIR": str(tmp_path)}
    save(values, [{"date": BASIS, "codes": {code: default() for code in CODES}}])
    return values


def path_of(env):
    return pathlib.Path(env["GHEYMAT_STATE_DIR"]) / ft.FILE_NAME


def save(env, records):
    path_of(env).write_bytes(ft._encrypt(headline_log.state_keys(env, ft.INFO), records))


def saved(env):
    return ft._decrypt(headline_log.state_keys(env, ft.INFO), path_of(env).read_bytes())


def run(env, now=TUESDAY_NIGHT, daily=DAILY):
    lines = []
    assert fl.main(env, now, lambda: daily, lines.append) == 0
    return lines


def logged(index, actual=100.0, bands=None, **codes):
    bands = bands or {"default": WIDE, "challenger": GOOD, "noChange": GOOD}
    entries = {code: {"target": day(index + 1), "basis": 100.0, "low": 95.0, "likely": 100.0, "high": 105.0,
                      "experts": bands, "regime": 0.1, "recordedAt": "x"} for code in CODES}
    return {"date": day(index), "learner": entries, "learnerWeights": EQUAL,
            "codes": {code: default(start=day(index), actual=actual, **codes) for code in CODES}}


def test_the_settings_are_fixed():
    assert fl.EXPERTS == ("default", "challenger", "noChange", "shadow") and fl.MEMORY_WEEKS == 52
    assert fl.RATE == pytest.approx(math.sqrt(8 * math.log(4) / 52)) and fl.SHARE == pytest.approx(1 / 52)
    assert fl.SINCE == date(2026, 12, 26) and fl.SINCE.weekday() == ft.WEEK_START
    for part in fl.PARTS:
        assert set(fl.START[part]) == set(fl.EXPERTS) and sum(fl.START[part].values()) == pytest.approx(1)
        assert min(fl.START[part].values()) > 0


def test_the_better_expert_gains_weight_by_the_stated_rule():
    out = fl.update(EQUAL, [row(default=WIDE, challenger=GOOD, noChange=GOOD, shadow=GOOD)])
    worst, best = math.exp(-fl.RATE), math.exp(-fl.RATE * 10 / 100)
    assert out["range"]["default"] == pytest.approx((1 - fl.SHARE) * worst / (worst + 3 * best) + fl.SHARE / 4)
    assert out["middle"]["default"] == pytest.approx((1 - fl.SHARE) * worst / (worst + 3) + fl.SHARE / 4)
    for part in fl.PARTS:
        assert sum(out[part].values()) == pytest.approx(1) and out[part]["challenger"] > 0.25


def test_range_and_middle_learn_apart():
    out = fl.update(EQUAL, [row(default=[95.0, 90.0, 105.0], challenger=[50.0, 100.0, 150.0])])
    assert out["range"]["default"] > out["range"]["challenger"]
    assert out["middle"]["default"] < out["middle"]["challenger"]


def test_a_week_counts_once_however_many_codes_it_has():
    one = row(default=WIDE, challenger=GOOD)
    few, many = fl.update(EQUAL, [one]), fl.update(EQUAL, [one] * 30)
    for part in fl.PARTS:
        assert few[part] == pytest.approx(many[part])


def test_a_perfect_or_empty_week_keeps_the_order():
    assert fl.update(fl.START, []) == fl.START
    perfect = [100.0, 100.0, 100.0]
    assert fl.update(EQUAL, [row(default=perfect, noChange=perfect)])["range"] == pytest.approx(EQUAL["range"])


def test_no_expert_is_locked_out_and_a_loser_recovers():
    weights = EQUAL
    for _ in range(500):
        weights = fl.update(weights, [row(default=WIDE, challenger=GOOD, noChange=GOOD)])
    assert fl.SHARE / 4 <= weights["range"]["default"] < 0.02
    for _ in range(60):
        weights = fl.update(weights, [row(default=GOOD, challenger=WIDE, noChange=WIDE)])
    assert weights["range"]["default"] > 0.5


def test_a_missing_expert_takes_the_average_loss_and_never_gains_by_absence():
    weights = EQUAL
    for _ in range(300):
        weights = fl.update(weights, [row(default=WIDE, challenger=GOOD, noChange=GOOD)])
    assert weights["range"]["shadow"] <= 0.25
    losses = fl.row_losses("middle", EQUAL, row(default=[0, 104.0, 0], challenger=[0, 102.0, 0]))
    assert losses == pytest.approx({"default": 0.04, "challenger": 0.02, "noChange": 0.03, "shadow": 0.03})


def test_one_extra_code_does_not_make_a_sparse_expert_look_worse():
    hard = row(default=WIDE, challenger=WIDE, noChange=WIDE)
    easy = row(default=GOOD, challenger=GOOD, noChange=GOOD, shadow=GOOD)
    out = fl.update(EQUAL, [hard, easy])
    assert out["range"] == pytest.approx(EQUAL["range"])


def test_the_combined_forecast_uses_the_experts_that_exist():
    weights = {"range": {"default": 0.6, "challenger": 0.2, "noChange": 0.1, "shadow": 0.1},
               "middle": {"default": 0.1, "challenger": 0.3, "noChange": 0.3, "shadow": 0.3}}
    low, middle, high = fl.combine(weights, {"default": [90, 100, 110], "challenger": [94, 104, 118]})
    assert (low, middle, high) == pytest.approx((91, 103, 112))
    assert fl.combine(weights, {"default": GOOD}) == pytest.approx(GOOD)


def test_the_middle_stays_inside_the_range():
    weights = {"range": {"default": 1.0, "challenger": 1e-9}, "middle": {"default": 1e-9, "challenger": 1.0}}
    assert fl.combine(weights, {"default": GOOD, "challenger": [190, 200, 210]})[1] == pytest.approx(105, abs=1e-3)
    assert fl.combine(weights, {"default": GOOD, "challenger": [10, 20, 30]})[1] == pytest.approx(95, abs=1e-3)


def test_only_closed_earlier_weeks_move_the_weights():
    rows = [row(default=WIDE, challenger=GOOD, noChange=GOOD)]
    weeks = {**week(0, rows), **week(1, rows), **week(2, rows)}
    out = fl.weights_by_week(weeks, EQUAL)
    once = fl.update(EQUAL, rows)
    assert out == {day(0): EQUAL, day(1): once, day(2): fl.update(once, rows)}
    changed = {**weeks, **week(2, [row(500.0, default=GOOD)])}
    assert fl.weights_by_week(changed, EQUAL) == out


def test_a_week_that_ends_after_the_next_basis_waits():
    rows = [row(default=WIDE, challenger=GOOD)]
    late = {**week(0, rows), **week(1, rows)}
    late[day(0)]["target"] = (date.fromisoformat(day(1)) + timedelta(days=1)).isoformat()
    assert fl.weights_by_week(late, EQUAL)[day(1)] == EQUAL


def test_an_open_week_waits_and_then_stops_blocking():
    rows = [row(default=WIDE, challenger=GOOD)]
    weeks = {**week(0, rows, waiting=True), **week(1, []), **week(2, [])}
    out = fl.weights_by_week(weeks, EQUAL)
    assert out[day(1)] == EQUAL and out[day(2)] == fl.update(EQUAL, rows)


def test_the_week_is_recorded_beside_the_default_with_its_weights(env):
    before = saved(env)[0]["codes"]
    assert run(env) == ["learner: no earlier weeks, starting weights used", "learner: recorded 3 codes"]
    record = saved(env)[0]
    assert record["codes"] == before
    for part in fl.PARTS:
        assert record["learnerWeights"][part] == pytest.approx(fl.START[part], abs=1e-6)
    entry = record["learner"]["usd"]
    assert entry["target"] == day(1) and entry["basis"] == 100.0 and entry["recordedAt"] == "2026-12-29T17:05:00Z"
    assert set(entry["experts"]) == {"default", "challenger", "noChange"}
    assert entry["experts"]["default"] == [90.0, 101.0, 110.0] and entry["experts"]["noChange"][1] == 100.0
    assert [entry["low"], entry["likely"], entry["high"]] == pytest.approx(
        fl.combine(fl.START, entry["experts"]), abs=0.02)
    assert entry["low"] <= entry["likely"] <= entry["high"] and 0 <= entry["regime"] <= 1


def test_a_second_run_changes_nothing(env):
    run(env)
    before = path_of(env).read_bytes()
    assert run(env, TUESDAY_NIGHT + timedelta(days=1)) == [] and path_of(env).read_bytes() == before


def test_the_shadow_is_used_when_it_is_on_the_same_day(env):
    record = saved(env)[0]
    save(env, [{**record, "weekly": {"usd": {"low": 80.0, "likely": 99.0, "high": 120.0}}}])
    run(env)
    found = saved(env)[0]["learner"]
    assert found["usd"]["experts"]["shadow"] == [80.0, 99.0, 120.0] and "shadow" not in found["eur"]["experts"]


@pytest.mark.parametrize("now", [
    TUESDAY_NIGHT - timedelta(days=1), TUESDAY_NIGHT.replace(hour=8), TUESDAY_NIGHT + timedelta(days=7)])
def test_nothing_is_recorded_early_in_publishing_hours_or_after_the_week(env, now):
    before = path_of(env).read_bytes()
    assert run(env, now) == [] and path_of(env).read_bytes() == before


def test_nothing_is_recorded_once_the_target_day_is_here(env):
    save(env, [{"date": BASIS, "codes": {"usd": default(target="2026-12-29")}}])
    assert run(env) == ["learner: no earlier weeks, starting weights used"] and "learner" not in saved(env)[0]


def test_weeks_before_the_start_date_are_left_alone(env, monkeypatch):
    monkeypatch.setattr(fl, "SINCE", FIRST + timedelta(days=7))
    assert run(env) == [] and "learner" not in saved(env)[0]


def test_later_prices_changed_prices_and_other_codes_are_not_used(env):
    plain = run(env) and saved(env)[0]["learner"]
    save(env, [{"date": BASIS, "codes": {code: default() for code in (*CODES, "btc")}}])
    later = {**prices(), "2026-12-27": [None, 900.0]}
    run(env, daily={"codes": {"usd": later, "eur": prices(last=101.0), "sek": prices(days=100)}})
    assert saved(env)[0]["learner"] == {"usd": plain["usd"]}


def test_earlier_weeks_shape_the_recorded_weights(env):
    save(env, [logged(0), {"date": day(1), "codes": {"usd": default(start=day(1))}}])
    daily = {"codes": {"usd": prices(end=day(1))}}
    assert run(env, TUESDAY_NIGHT + timedelta(days=7), daily) == ["learner: recorded 1 codes"]
    weights = saved(env)[1]["learnerWeights"]
    assert weights["range"]["default"] < fl.START["range"]["default"]


def test_a_week_recorded_twice_counts_once_from_its_first_record():
    first, later, following = logged(0), logged(0, actual=300.0), logged(1)
    later["date"] = (FIRST + timedelta(days=2)).isoformat()
    records = [later, first, following, {"date": day(3), "codes": {}}]
    assert list(fl.read_weeks(records, print)) == [day(0), day(1)]
    out = fl.summary(records, print)
    assert out["independentWeeks"] == 2 and set(out["weights"]) == {day(0), day(1)}
    assert out["totals"] == fl.summary([first, following, records[-1]], print)["totals"]


def test_a_damaged_first_record_leaves_the_week_to_the_next_one():
    broken, later = logged(0), logged(0)
    broken["learner"]["usd"]["experts"] = {"default": [1.0]}
    later["date"] = (FIRST + timedelta(days=2)).isoformat()
    assert list(fl.read_weeks([broken, later], lambda *_: None)) == [later["date"]]


def test_a_week_without_the_dollar_is_recorded_from_another_currency(env):
    sunday, monday = day_after(1), day_after(2)
    save(env, [{"date": BASIS, "codes": {"btc": default()}},
               {"date": sunday, "codes": {"eur": default(start=sunday)}},
               {"date": monday, "codes": {"sek": default(start=monday)}}])
    run(env, daily={"codes": {code: prices(end=sunday) for code in CODES}})
    assert [set(r.get("learner", {})) for r in saved(env)] == [set(), {"eur"}, set()]


def test_the_first_dollar_day_is_used_before_other_currencies(env):
    sunday, monday = day_after(1), day_after(2)
    save(env, [{"date": BASIS, "codes": {"eur": default()}},
               {"date": sunday, "codes": {"usd": default(start=sunday)}},
               {"date": monday, "codes": {"usd": default(start=monday)}}])
    run(env, daily={"codes": {code: prices(end=sunday) for code in CODES}})
    assert ["learner" in r for r in saved(env)] == [False, True, False]


def test_crypto_alone_records_no_week(env):
    save(env, [{"date": BASIS, "codes": {"btc": default()}}])
    assert run(env) == [] and "learner" not in saved(env)[0]


def test_the_day_with_the_weekly_forecast_is_used(env):
    sunday = day_after(1)
    save(env, [{"date": BASIS, "codes": {"usd": default()}},
               {"date": sunday, "codes": {"usd": default(start=sunday)}, "weekly": {"usd": SHADOW}}])
    lines = run(env, daily={"codes": {"usd": prices(end=sunday)}})
    first, second = saved(env)
    assert "learner" not in first and second["learner"]["usd"]["experts"]["shadow"] == [80.0, 99.0, 120.0]
    assert UNUSED not in lines


def test_a_weekly_forecast_that_cannot_be_used_is_logged(env):
    run(env)
    record = saved(env)[0]
    save(env, [{**record, "weekly": {"usd": SHADOW}}])
    before = path_of(env).read_bytes()
    assert run(env, TUESDAY_NIGHT + timedelta(days=1)) == [UNUSED] and path_of(env).read_bytes() == before
    sunday = day_after(1)
    save(env, [{"date": BASIS, "codes": {"usd": default()}},
               {"date": sunday, "codes": {"eur": default(start=sunday)}, "weekly": {"eur": SHADOW}}])
    assert run(env)[-1] == UNUSED and "learner" in saved(env)[0]


def test_a_damaged_week_is_left_out_with_one_line(env):
    broken = logged(0)
    broken["learner"]["usd"]["experts"] = {"default": [1.0]}
    lines = []
    assert fl.read_weeks([broken, logged(1)], lines.append).keys() == {day(1)}
    assert lines == ["learner: 1 damaged weeks left out"]


def test_failures_are_quiet_and_keep_the_log(env, monkeypatch):
    before = path_of(env).read_bytes()
    assert run(env, daily=None) == ["::warning::learner: no history"]
    assert run(env, daily={"codes": 1})[-1] == "learner: failed (TypeError)"
    assert path_of(env).read_bytes() == before
    assert run({**env, "GHEYMAT_PAYLOAD_KEY": ""})[-1:] in ([], ["ai: track off (no key)"])
    monkeypatch.setattr(ft, "flush", lambda *a: False)
    assert run(env)[-1] == "learner: recorded 0 codes"


def test_a_lost_log_starts_from_the_starting_weights(env):
    path_of(env).unlink()
    assert run(env) == []
    save(env, [{"date": BASIS, "codes": {"usd": default()}}])
    assert run(env)[0] == "learner: no earlier weeks, starting weights used"


def test_a_backup_restore_keeps_learner_entries(env):
    folder = pathlib.Path(env["GHEYMAT_STATE_DIR"])
    save(env, [{"date": BASIS, "codes": {}, "learner": {"usd": {"low": 1}}}])
    (folder / (ft.FILE_NAME + ".corrupt")).write_bytes(ft._encrypt(
        headline_log.state_keys(env, ft.INFO),
        [{"date": BASIS, "codes": {}, "learner": {"eur": {"low": 2}}, "learnerWeights": EQUAL}]))
    record = ft.open_state(folder, lambda *_: None, env)["records"][BASIS]
    assert record["learner"] == {"usd": {"low": 1}, "eur": {"low": 2}} and record["learnerWeights"] == EQUAL


def test_learner_entries_never_reach_the_published_track_or_the_live_totals(env):
    run(env)
    state = ft.open_state(env["GHEYMAT_STATE_DIR"], lambda *_: None, env)
    assert ft.own_track(state, "usd") == [] and ar.track_stats(env["GHEYMAT_STATE_DIR"], env)["scored"] == 0


def test_the_report_scores_each_closed_week_once(env):
    save(env, [logged(0), logged(1, actual=106.0), logged(2, actual=None)])
    lines = []
    out = fl.report(env["GHEYMAT_STATE_DIR"], env, lines.append)
    assert lines == ["report: learner weeks=2 rule=open"] and out["independentWeeks"] == 2
    assert list(out["weeks"]) == [day(0), day(1)] and out["weeks"][day(0)]["codes"] == 3
    assert out["weeks"][day(1)]["learner"] == pytest.approx({"range": 0.2, "middle": 0.06, "inside": 0})
    assert out["weeks"][day(1)]["default"] == pytest.approx({"range": 1.0, "middle": 0.16, "inside": 1})
    assert out["totals"]["learner"] == pytest.approx({"range": 0.15, "middle": 0.03, "inside": 0.5})
    assert set(out["weights"]) == {day(0), day(1), day(2)} and out["promotion"] == {"met": False, "reason": "weeks"}
    json.dumps(out)


def test_the_report_survives_a_missing_empty_or_broken_log(tmp_path, env):
    lines = []
    assert fl.report(tmp_path / "none", env, print) is None
    out = fl.report(tmp_path, env, lines.append)
    assert out["totals"] is None and out["independentWeeks"] == 0
    path_of(env).write_bytes(b"broken")
    assert fl.report(tmp_path, env, lines.append) is None
    assert lines == ["report: learner weeks=0 rule=open", "report: learner failed (Error)"]


def history(weeks, **bands):
    good = {"default": [80.0, 101.0, 97.0], "challenger": GOOD, "noChange": [80.0, 101.0, 120.0], **bands}
    out = [logged(i, bands=good if i % 5 else {**good, "default": [80.0, 101.0, 120.0]}) for i in range(weeks)]
    for i, record in enumerate(out):
        if i % 5 == 0:
            for code in CODES:
                record["learner"][code].update(low=101.0, high=106.0)
    return [*out, {"date": day(weeks), "codes": {}}]


def test_the_promotion_rule_needs_two_years_and_then_only_adds_a_note():
    early, late = (fl.summary(history(n), print)["promotion"] for n in (103, 104))
    assert early == {"met": False, "reason": "weeks"}
    assert late == {"met": True, "reason": "all-conditions-met", "note": fl.PROMOTION_NOTE}
    assert fl.PROMOTION_WEEKS == 104 == fc.MIN_BACKTEST_WEEKS


def test_the_promotion_rule_keeps_every_condition_of_the_switch_rule(monkeypatch):
    import forecast_eval
    monkeypatch.setattr(forecast_eval, "switch_decision", lambda a, b: {"switch": False, "reason": "score-gain"})
    assert fl.summary(history(104), print)["promotion"] == {"met": False, "reason": "score-gain"}


def test_a_code_counts_for_promotion_only_with_its_own_full_history():
    records = history(104)
    del records[3]["learner"]["sek"]
    assert set(fl.switch_rows(fl.read_weeks(records, print), "learner")) == {"usd", "eur"}


def test_a_worse_middle_stops_the_promotion():
    best = fl.summary(history(104, noChange=[80.0, 100.0, 120.0]), print)["promotion"]
    assert best["met"] is True
    records = history(104, noChange=[80.0, 100.0, 120.0])
    records[0]["learner"]["usd"]["likely"] = 102.0
    assert fl.summary(records, print)["promotion"] == {"met": False, "reason": "middle-error"}


def test_the_existing_challenger_is_unchanged():
    assert (fc.DEFAULT_METHOD, fc.CHALLENGER, fc.CHALLENGER_SINCE) == ("fhs", "mix", date(2026, 12, 5))


def test_the_step_runs_after_the_prices_and_cannot_fail_the_run():
    step = PUBLISH.split("- name: Forecast learner\n")[1].split("- name: ")[0]
    assert "github.ref == 'refs/heads/master'" in step and "continue-on-error: true\n" in step
    assert "run: timeout 12 python tools/forecast_learner.py\n" in step
    names = ("Run loop", "Weekly range shadow", "Forecast learner", "Save feed state")
    order = [PUBLISH.index(f"- name: {name}\n") for name in names]
    assert order == sorted(order)
