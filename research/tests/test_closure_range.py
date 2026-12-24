import json
import math
import random
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import closure_range as cr

nd, fc = cr.nd, cr.fc
CODES = ["emami", "azadi", "usd", "eur"]


def calendar(years=8, seed=4):
    rng, day, out = random.Random(seed), nd.HISTORY_END - timedelta(days=365 * years), []
    while day <= nd.HISTORY_END:
        if day.weekday() != fc.FRIDAY and rng.random() > 0.03:
            out.append(day)
        day += timedelta(days=1)
    return out


DAYS = calendar()


@pytest.fixture(autouse=True)
def fewer_draws(monkeypatch):
    monkeypatch.setattr(nd, "DRAWS", 400)


@pytest.fixture(scope="module")
def wide():
    return cr.market(DAYS, 1.0, 1, CODES)


def test_the_rules_are_fixed():
    assert (cr.SHRINK_DAYS, cr.LOOKBACK, fc.BAND) == (20, timedelta(days=1095), 0.8)
    assert (cr.CLOSURE_COVERAGE, cr.ORDINARY_COVERAGE, cr.ORDINARY_RECENT) == ((0.75, 0.85), (0.78, 0.82), (0.75, 0.85))
    assert cr.DECIDING_FRIDAYS == (493, 42)
    assert (nd.LAST_WEEKS, nd.BLOCK_WEEKS, nd.HISTORY_END) == (52, 4, date(2026, 12, 23))


def test_without_learning_the_rule_is_the_earlier_range_exactly(wide):
    rng = random.Random(7)
    holed = {code: {d: p for d, p in prices.items() if rng.random() > 0.02} for code, prices in wide.items()}
    holed["usd"] = {d: p * (10 if i > 900 else 1) for i, (d, p) in enumerate(holed["usd"].items())}
    rows, _ = cr.walk(holed, DAYS, False)
    for code, prices in holed.items():
        plain = {r["day"]: r for r in nd.code_rows((code, prices, DAYS))["rows"]}
        mine = {day: row for (c, day), row in rows.items() if c == code}
        assert mine.keys() == plain.keys() and len(mine) > 500
        for day, row in mine.items():
            assert row["band"] == pytest.approx(plain[day]["bands"]["follows"], rel=1e-9)
            assert row["moved"] == pytest.approx(plain[day]["moved"], rel=1e-9)


def test_a_price_that_repeats_too_often_gets_no_range(wide):
    rng, last, still = random.Random(3), None, {}
    for day, price in wide["usd"].items():
        last = still[day] = last if last and rng.random() < 0.3 else price
    rows, _ = cr.walk({"usd": still, "eur": wide["eur"]}, DAYS, True)
    assert {code for code, _ in rows} == {"eur"}


def test_the_learned_number_is_the_smallest_that_holds_four_in_five():
    learner, first = cr.Learner(True), date(2025, 1, 4)
    for n in range(10):
        learner.add(first + timedelta(days=7 * n), [float(n)] * (n + 1))
    known = first + timedelta(days=70)
    assert learner.value(known) == pytest.approx(7 * 10 / 30)
    assert learner.value(first - timedelta(days=1)) == 0.0
    assert cr.Learner(False).value(known) == 0.0
    low = cr.Learner(True)
    low.add(first, [-0.5, -0.2])
    assert low.value(known) == 0.0


def test_a_day_with_many_codes_weighs_as_much_as_a_day_with_few():
    learner, first = cr.Learner(True), date(2025, 1, 4)
    learner.add(first, [9.0] * 50)
    for n in range(1, 10):
        learner.add(first + timedelta(days=7 * n), [1.0])
    assert learner.value(first + timedelta(days=70)) == pytest.approx(10 / 30)


@pytest.mark.parametrize("moved", [0.03, -0.03, 0.005])
def test_the_needed_number_is_where_the_range_just_holds(moved):
    band = (-0.01, 0.02)
    value = cr.needed(moved, band, 2)
    for extra, held in ((value + 1e-6, True), (value - 1e-6, False)):
        wide_enough = math.sqrt(max(0.0, 1 + extra * 2))
        assert (band[0] * wide_enough <= moved <= band[1] * wide_enough) is held


def test_nothing_after_the_basis_day_changes_a_range(wide):
    target = next(d for d, before in zip(DAYS[-60:], DAYS[-61:]) if (d - before).days > 1)
    basis = DAYS[DAYS.index(target) - 1]
    before = {k: r["band"] for k, r in cr.walk(wide, DAYS, True)[0].items() if k[1] <= target}
    later = {c: {d: p * (1.3 if d > basis else 1) for d, p in prices.items()} for c, prices in wide.items()}
    after = {k: r["band"] for k, r in cr.walk(later, DAYS, True)[0].items() if k[1] <= target}
    assert before == after and any(k[1] == target for k in before)


def test_a_real_closure_effect_is_repaired_and_passes():
    days = calendar(years=13)
    rows, learned = cr.both(cr.market(days, 1.0, 1, [f"m{n}" for n in range(12)]), days)
    out = cr.decide(rows)
    assert out["closureEarlier"]["plainCoverage"] < 0.72 < 0.76 < out["closureEarlier"]["coverage"] < 0.84
    assert {name for name, held in out["verdict"]["legs"].items() if not held} <= {"closureRecent"}
    assert out["ordinaryEarlier"]["coverage"] < out["ordinaryEarlier"]["plainCoverage"]
    assert 0.5 < list(learned.values())[-1] < 1.8


def test_without_an_effect_there_is_no_pass():
    out = cr.decide(cr.both(cr.market(DAYS, 0.0, 2, CODES), DAYS)[0])
    assert out["verdict"]["passes"] is False and out["closureEarlier"]["widthRatio"] < 1.15


def part(coverage=0.8, low=0.01, high=0.02):
    return {"coverage": coverage, "interval95": [low, high], "interval99": [low, high]}


@pytest.mark.parametrize("name, value, passes", [
    ("deciding", part(), True), ("deciding", part(low=-0.02, high=0.001), True),
    ("deciding", part(low=-0.02, high=-0.01), False), ("ordinaryRecent", part(coverage=0.83), True),
    ("ordinaryRecent", part(coverage=0.86), False), ("ordinaryRecent", part(coverage=0.74), False),
    ("closureEarlier", part(low=0.0), False), ("closureEarlier", part(coverage=0.86), False),
    ("closureRecent", part(coverage=0.74), False), ("closureRecent", part(low=-1), True),
    ("ordinaryEarlier", part(coverage=0.83), False), ("ordinaryEarlier", part(coverage=0.77), False)])
def test_a_pass_needs_every_condition(name, value, passes):
    parts = {n: part() for n in ("deciding", "closureEarlier", "closureRecent", "ordinaryEarlier", "ordinaryRecent")} | {name: value}
    assert cr.verdict(parts)["passes"] is passes


def as_codes(closes):
    return {code: {d.isoformat(): [None, p] for d, p in prices.items()} for code, prices in closes.items()}


def test_the_job_scores_once_on_the_counted_input_and_logs_only_a_status(tmp_path, monkeypatch, wide):
    monkeypatch.chdir(tmp_path)
    codes, source, lines = as_codes(wide), tmp_path / "in.json", []
    source.write_text(json.dumps(codes))
    env = {cr.OWNER_KEY: "CQ" + "A" * 41 + "="}

    def go(command, first=lambda env: None):
        return cr.main([command, str(source)], env, lines.append, first)

    assert go("run") == 1 and "study: failed (Unscored)" in lines
    monkeypatch.setattr(cr, "INPUT_HASH", cr.hash_of(codes))
    assert go("run") == 1 and go("rehearse") == 1 and lines.count("study: failed (Unscored)") == 3
    shutil.rmtree(tmp_path / ".study-out")
    rows = list(cr.walk(wide, DAYS, False)[0].values())
    monkeypatch.setattr(cr, "DECIDING_FRIDAYS", tuple(
        len({r["day"] for r in part if cr.friday_only(r)}) for part in cr.periods(rows)))

    def taken(env):
        raise cr.Unscored
    assert go("run", taken) == 1
    assert [go(command) for command in ("count", "rehearse", "run")] == [0, 0, 0]
    assert not (tmp_path / ".study-out/rehearse").exists() and (tmp_path / ".study-out/run/owner/result.bin").is_file()
    assert all(line.startswith("study: ") and "." not in line for line in lines)


@pytest.mark.parametrize("owner", [{}, {cr.OWNER_KEY: ""}, {cr.OWNER_KEY: "AAAA"}, {cr.OWNER_KEY: "not a key"}])
def test_without_a_valid_owner_key_nothing_is_scored(tmp_path, monkeypatch, owner):
    monkeypatch.chdir(tmp_path)
    source, good, scored, lines = tmp_path / "in.json", "CQ" + "A" * 41 + "=", [], []
    source.write_text("{}")
    monkeypatch.setattr(cr, "INPUT_HASH", cr.hash_of({}))
    monkeypatch.setattr(cr, "score", scored.append)

    def go(env):
        return cr.main(["run", str(source)], env, lines.append, lambda env: None)

    with pytest.raises(cr.Unscored):
        cr.expect_owner_key(owner)
    assert go({cr.STUDY_KEY: good, **owner}) == 1 and lines[0] == "study: failed (Unscored)" and not scored
    assert go({cr.OWNER_KEY: good}) == 0 and scored == [{}]


@pytest.mark.parametrize("count, stops", [(0, False), (1, True), (None, True)])
def test_only_a_clear_zero_lets_the_run_start(count, stops):
    class Http:
        def get(self, url, params, **_):
            assert params["name"] == "closure-range-run"
            return self

        def raise_for_status(self):
            if count is None:
                raise OSError

        def json(self):
            return {"total_count": count}

    env = {"GITHUB_REPOSITORY": "x/y", "GH_TOKEN": "t"}
    if stops:
        with pytest.raises((cr.Unscored, OSError)):
            cr.expect_first_run(env, Http())
    else:
        assert cr.expect_first_run(env, Http()) is None


def test_only_a_scored_run_leaves_the_mark():
    text = (ROOT / ".github/workflows/closure-range.yml").read_text()
    kept = text.split("- name: Keep the scored result")[1].split("- name:")[0]
    assert "if: ${{ success() && env.STEP == 'run' }}" in kept and f"name: {cr.RUN_ARTIFACT}\n" in kept
    assert "if-no-files-found: error" in kept and "write" not in text and "schedule" not in text


def test_a_plain_friday_is_told_apart_from_other_closures():
    saturday, sunday = date(2026, 12, 12), date(2026, 12, 13)
    assert [cr.friday_only({"day": d, "closed": n}) for d, n in ((saturday, 1), (saturday, 2), (sunday, 1))] == [
        True, False, False]


def test_only_normal_fridays_and_ordinary_days_decide(wide):
    rows, _ = cr.both(wide, DAYS)
    others = [r for r in rows if r["closed"] and not cr.friday_only(r)]
    spoiled = [{**r, "moved": 5.0} if r in others else r for r in rows]
    assert len(others) > 50 and cr.decide(spoiled) == cr.decide(rows)
    out = cr.decide(rows)
    assert out["deciding"]["days"] == sum(out[n]["days"] for n in (
        "closureEarlier", "closureRecent", "ordinaryEarlier", "ordinaryRecent"))


def test_the_study_copy_of_a_score_needs_the_kept_mark():
    text = (ROOT / ".github/workflows/closure-range.yml").read_text()
    copy = text.split("- name: Upload the study's sealed result")[1]
    assert "if: ${{ success() || (!cancelled() && env.STEP != 'run') }}" in copy
    assert text.index("- name: Keep the scored result") < text.index("- name: Upload the study's sealed result")


def test_the_power_estimate_reports_every_effect(monkeypatch, wide):
    monkeypatch.setattr(cr, "SAMPLES", 1)
    monkeypatch.setattr(cr, "SAMPLE_DRAWS", 20)
    assert [row["effect"] for row in cr.power(as_codes(wide))["power"]] == list(cr.EFFECTS)
