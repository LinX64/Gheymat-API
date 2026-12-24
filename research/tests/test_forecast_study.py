import json
import math
import pathlib
import random
import sys
from datetime import date, timedelta

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]

import forecast_study as fs
import gheymat_forecast as fc
import night_export
import pooled_model as pm

DAYS = 700


def walk(seed, days=DAYS, end=fs.HISTORY_END):
    rng = random.Random(seed)
    price, out = 1000.0, []
    for i in range(days):
        day = end - timedelta(days=days - 1 - i)
        if day.weekday() == fc.FRIDAY:
            continue
        price *= math.exp(rng.gauss(0, 0.01))
        out.append((day, price))
    return out


@pytest.fixture(scope="module")
def closes():
    return {"usd": walk(1), "eur": walk(2), "gram": walk(3)}


@pytest.fixture(scope="module")
def rows(closes):
    return fs.build_rows(closes)


def test_features_and_ranges_use_nothing_after_the_basis_day(closes, rows):
    cut = fs.HISTORY_END - timedelta(days=100)
    head = fs.build_rows({c: [p for p in points if p[0] <= cut] for c, points in closes.items()})
    full = {(r["code"], r["basis"]): r for r in rows}
    assert len(head) > 100
    for row in head:
        same = full[(row["code"], row["basis"])]
        assert (row["x"], row["offset"], row["default"]) == (same["x"], same["offset"], same["default"])
        if row["basis"] <= cut - fs.WEEK:
            assert row["actual"] == same["actual"]
        if "nochange" in row:
            assert row["nochange"] == same["nochange"]


def test_the_reference_is_the_published_range(closes, rows):
    series = fc.Series(closes["eur"])
    picked = [r for r in rows if r["code"] == "eur"][::40]
    assert picked
    for row in picked:
        assert row["default"] == fc.method_band(series, row["basis"], fc.DEFAULT_METHOD)


def test_all_codes_share_the_weekly_dates(rows):
    weeks = {}
    for row in rows:
        if "week" in row:
            weeks.setdefault(row["code"], set()).add(row["week"])
    assert weeks["usd"] == weeks["eur"] == weeks["gram"] and len(weeks["usd"]) > 20


def test_every_fold_is_purged(rows, monkeypatch):
    monkeypatch.setattr(fs, "FIRST_TRAIN_WEEKS", 30)
    monkeypatch.setattr(fs, "REFIT_WEEKS", 10)
    monkeypatch.setattr(fs, "WATCH_WEEKS", 10)
    plan = fs.folds(rows)
    assert len(plan) >= 2
    for fold in plan:
        assert fold["inner"] and fold["watch"] and fold["test"]
        first_test = min(r["basis"] for r in fold["test"])
        assert max(r["target"] for r in fold["train"]) <= first_test
        assert max(r["basis"] for r in fold["train"]) + timedelta(days=fs.PURGE_DAYS) <= first_test
        assert max(r["target"] for r in fold["inner"]) <= min(r["basis"] for r in fold["watch"])
    tested = [(r["code"], r["week"]) for fold in plan for r in fold["test"]]
    assert len(tested) == len(set(tested))


@pytest.mark.parametrize("hidden", [0, 4])
def test_gradients_match_finite_differences(hidden):
    rng = np.random.default_rng(3)
    x, offset, z = rng.normal(size=(40, 5)), rng.normal(size=(40, 3)), rng.normal(size=40)
    params = [p + rng.normal(0, 0.3, p.shape) for p in pm.start(5, hidden, rng)]
    for i, grad in enumerate(pm.gradients(params, x, offset, z)):
        spot = tuple(0 for _ in params[i].shape)
        ends = []
        for step in (1e-6, -1e-6):
            moved = [p.copy() for p in params]
            moved[i][spot] += step
            ends.append(pm.pinball(offset + pm.forward(moved, x)[1], z))
        assert grad[spot] == pytest.approx((ends[0] - ends[1]) / 2e-6, abs=1e-5)


def signal(count, seed):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(count, 4))
    return x, np.tile([-1.28, 0.0, 1.28], (count, 1)), 1.5 * x[:, 0] + rng.normal(0, 0.3, count)


@pytest.mark.parametrize("hidden", [0, 16])
def test_a_real_signal_is_learned_and_ranges_never_cross(hidden, monkeypatch):
    monkeypatch.setattr(pm, "SEEDS", (0, 1))
    monkeypatch.setattr(pm, "LEARNING_RATE", 2e-2)
    train, test = signal(6000, 1), signal(1000, 2)
    bands, chosen = pm.fit_predict(train, tuple(a[:4000] for a in train), tuple(a[4000:] for a in train), test, hidden)
    assert pm.pinball(bands, test[2]) < 0.5 * pm.pinball(test[1], test[2])
    assert (np.diff(bands, axis=1) >= 0).all() and min(chosen) > 0


def test_no_training_gives_back_the_reference():
    x, offset, z = signal(50, 1)
    for hidden in (0, 16):
        params, _ = pm.train(x, offset, z, hidden, 0, 0)
        assert np.array_equal(pm.predict(params, x, offset), offset)


def test_test_rows_do_not_touch_the_scaling(monkeypatch):
    monkeypatch.setattr(pm, "SEEDS", (0,))
    monkeypatch.setattr(pm, "MAX_EPOCHS", 2)
    train, test = signal(3000, 1), signal(200, 2)
    parts = tuple(a[:2000] for a in train), tuple(a[2000:] for a in train)
    whole = pm.fit_predict(train, *parts, test, 16)[0]
    alone = pm.fit_predict(train, *parts, tuple(a[:1] for a in test), 16)[0]
    assert np.allclose(whole[:1], alone)


def test_gain_is_measured_by_blocks_of_weeks():
    base = [(1.0 + i % 3, 1.0 + i % 3) for i in range(60)]
    assert fs.gain(base) == {"gain": 0.0, "low": 0.0, "high": 0.0}
    better = fs.gain([(a, a / 2) for a, _ in base])
    assert better["gain"] == pytest.approx(0.5) and better["low"] == pytest.approx(0.5)
    mixed = fs.gain([(1.0, 0.5 if i % 3 else 1.4) for i in range(60)])
    assert mixed["low"] < mixed["gain"] < mixed["high"]


def judged(low=0.01, final=0.01, coverage=0.8, recent=0.8, error=0.01):
    stats = {"default": {"medianError": 0.02}, "nochange": {"medianError": 0.015},
             "mlp": {"medianError": error, "coverage": coverage}}
    walk = {"methods": stats, "gains": {"mlp": {"scoreVsdefault": {"low": low}}}}
    last = {"methods": {"mlp": {"coverage": recent}}, "gains": {"mlp": {"scoreVsdefault": {"gain": final}}}}
    return fs.verdict(walk, last, "mlp")


def test_the_verdict_needs_every_condition():
    assert judged()
    for failing in ({"low": 0.0}, {"final": 0.0}, {"coverage": 0.7}, {"recent": 0.6}, {"error": 0.016}):
        assert not judged(**failing)


def test_a_short_history_is_left_out():
    points = {"usd": walk(1), "new": walk(2, days=200)}
    given = {c: [{"date": d.isoformat(), "price": p} for d, p in rows] for c, rows in points.items()}
    assert list(fs.usable(given)) == ["usd"]


def quick(monkeypatch):
    for name, value in {"FIRST_TRAIN_WEEKS": 30, "REFIT_WEEKS": 15, "WATCH_WEEKS": 10, "FINAL_WEEKS": 10,
                        "DRAWS": 50, "WORKERS": 1}.items():
        monkeypatch.setattr(fs, name, value)
    monkeypatch.setattr(pm, "SEEDS", (0,))
    monkeypatch.setattr(pm, "MAX_EPOCHS", 1)


def test_the_whole_run_seals_its_numbers_and_logs_none(tmp_path, monkeypatch, closes):
    quick(monkeypatch)
    source = tmp_path / "history.json"
    source.write_text(json.dumps({c: [{"date": d.isoformat(), "price": p} for d, p in r] for c, r in closes.items()}))
    public = night_export.keygen(tmp_path / "private")
    lines = []
    assert fs.run({"GHEYMAT_OWNER_PUBKEY": public}, source, tmp_path / "out", lines.append) == 0
    assert len(lines) == 1 and lines[0].startswith("study: sealed=1 seconds=")
    body = json.loads(night_export.decrypt_report((tmp_path / "private").read_bytes(),
                                                  (tmp_path / "out" / "study.bin").read_bytes()))
    assert body["codes"] == 3 and body["final"]["weeks"] == 10 and set(body["passes"]) == set(fs.MODELS)
    assert body["walk"]["rows"] == 3 * body["walk"]["weeks"]


def test_a_failure_is_named_in_the_log_and_explained_only_in_the_seal(tmp_path, monkeypatch):
    quick(monkeypatch)
    source = tmp_path / "history.json"
    source.write_text("private words")
    lines = []
    assert fs.run({"GHEYMAT_OWNER_PUBKEY": night_export.keygen(tmp_path / "private")}, source, tmp_path / "out",
                  lines.append) == 1
    assert "private" not in " ".join(lines) and lines[0] == "study: failed (JSONDecodeError)"
