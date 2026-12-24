import base64
import importlib.util
import json
import pathlib
import sys
from datetime import UTC, date, datetime, timedelta

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("gheymat_ai", TOOLS / "gheymat_ai.py")
ai = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ai)
FSPEC = importlib.util.spec_from_file_location("test_gheymat_forecast", pathlib.Path(__file__).resolve().parent / "test_gheymat_forecast.py")
tf = importlib.util.module_from_spec(FSPEC)
FSPEC.loader.exec_module(tf)
import headline_log

NOW = datetime(2026, 11, 9, 2, 30, tzinfo=UTC)


def daily_from(points_by_code):
    return {"start": "2012-10-09", "codes": {c: {p["date"]: [None, p["price"]] for p in pts}
                                             for c, pts in points_by_code.items()}}


class Store:
    def __init__(self):
        self.docs = {}
        self.writes = []

    def write(self, logical, obj):
        self.docs[logical] = json.loads(json.dumps(obj))
        self.writes.append(logical)

    def load(self, logical):
        return self.docs.get(logical)


def test_publishes_passing_codes_and_lists_them_in_the_brief():
    store = Store()
    daily = daily_from({"usd": tf.walk(seed=7), "gram": tf.walk(years=1)})
    summary = ai.publish(daily, store.write, store.load, NOW)
    assert summary["published"] == ["usd"] and summary["withheld"] == {"gram": "history"}
    assert "v1/ai/forecast/usd" in store.docs and "v1/ai/forecast/gram" not in store.docs
    brief = store.docs["v1/ai/brief"]
    assert brief["forecastCodes"] == ["usd"]
    assert brief["cards"] == [{"kind": "forecast", "code": "usd"}]
    assert brief["en"] and brief["fa"] and "1" not in brief["fa"]
    assert store.docs["v1/ai/forecast/usd"]["generatedAt"] == "2026-11-09T02:30:00Z"


def test_unchanged_close_reseals_the_previous_document_unchanged():
    store = Store()
    daily = daily_from({"usd": tf.walk(seed=7)})
    ai.publish(daily, store.write, store.load, NOW)
    first = store.docs["v1/ai/forecast/usd"]
    first_brief = store.docs["v1/ai/brief"]
    store.writes.clear()
    summary = ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=6))
    assert summary["resealed"] == 1 and summary["rebuilt"] == 0
    assert "v1/ai/forecast/usd" in store.writes and "v1/ai/brief" in store.writes
    assert store.docs["v1/ai/forecast/usd"] == first
    assert store.docs["v1/ai/brief"] == first_brief


def test_new_close_rebuilds_the_forecast():
    store = Store()
    pts = tf.walk(seed=7)
    ai.publish(daily_from({"usd": pts[:-1]}), store.write, store.load, NOW - timedelta(days=1))
    summary = ai.publish(daily_from({"usd": pts}), store.write, store.load, NOW)
    assert summary["rebuilt"] == 1
    assert store.docs["v1/ai/forecast/usd"]["basis"]["date"] == pts[-1]["date"]


def test_stale_close_is_not_resealed_forever():
    store = Store()
    daily = daily_from({"usd": tf.walk(seed=7)})
    ai.publish(daily, store.write, store.load, NOW)
    summary = ai.publish(daily, store.write, store.load, NOW + timedelta(days=5))
    assert summary["published"] == [] and summary["withheld"]["usd"] in ("basis-stale", "recent-gap")
    assert store.docs["v1/ai/brief"]["forecastCodes"] == []


def test_budget_stops_work_and_records_it():
    store = Store()
    ticks = iter([0.0, 0.0, 999.0, 999.0, 999.0])
    daily = daily_from({"aaa": tf.walk(seed=7), "bbb": tf.walk(seed=11)})
    summary = ai.publish(daily, store.write, store.load, NOW, budget_seconds=1.0, clock=lambda: next(ticks))
    assert summary["published"] == ["aaa"] and summary["withheld"] == {"bbb": "budget"}


def test_run_step_never_raises(capsys):
    def boom(*_):
        raise RuntimeError("disk full")
    assert ai.run_step(daily_from({"usd": tf.walk(seed=7)}), boom, lambda _: None, NOW) is None
    assert "prices unaffected" in capsys.readouterr().out


def test_tehran_day_rolls_over_at_2030_utc():
    assert ai.tehran_today(datetime(2026, 11, 8, 20, 29, tzinfo=UTC)).isoformat() == "2026-11-08"
    assert ai.tehran_today(datetime(2026, 11, 8, 20, 31, tzinfo=UTC)).isoformat() == "2026-11-09"


def test_default_today_uses_the_tehran_trading_day():
    assert ai.default_today(datetime(2026, 11, 8, 20, 29, tzinfo=UTC)).isoformat() == "2026-11-08"
    assert ai.default_today(datetime(2026, 11, 8, 20, 31, tzinfo=UTC)).isoformat() == "2026-11-09"


def test_run_step_passes_refresh_news_through(monkeypatch):
    seen = []
    monkeypatch.setattr(ai.gheymat_news, "publish", lambda *a, **k: seen.append(k.get("refresh")) or None)
    store = Store()
    ai.run_step(daily_from({}), store.write, store.load, NOW, log=lambda *_: None, env={}, refresh_news=False)
    ai.run_step(daily_from({}), store.write, store.load, NOW, log=lambda *_: None, env={})
    assert seen == [False, True]


def test_a_failing_step_logs_only_the_exception_type():
    def boom(*_args, **_kwargs):
        raise RuntimeError("request to https://example.invalid/secret-path failed")

    logs = []
    assert ai.run_step(daily_from({"usd": tf.walk(seed=7)}), boom, lambda _: None, NOW, log=logs.append, env={}) is None
    assert any("step failed" in line for line in logs)
    assert not any("http" in line or "secret-path" in line for line in logs)


class CsvHttp:
    def __init__(self):
        self.calls = 0

    def get(self, url, timeout=None):
        self.calls += 1
        rows = "\n".join(f"2026-10-{d:02d},{70 + d}" for d in range(1, 29))
        return type("R", (), {"status_code": 200, "text": "DATE,VALUE\n" + rows})()


def run_shadow(env, http, monkeypatch=None):
    store = Store()
    logs = []
    daily = daily_from({"usd": tf.walk(seed=7)})
    summary = ai.run_step(daily, store.write, store.load, NOW, log=logs.append, env=env, signals_http=http)
    return summary, store, logs


def test_shadow_flag_unset_never_touches_signals_http():
    http = CsvHttp()
    _, _, logs = run_shadow({}, http)
    assert http.calls == 0 and not any("signal shadow" in m for m in logs)


def test_shadow_flag_logs_one_line_and_changes_no_document():
    http = CsvHttp()
    off_summary, off_store, _ = run_shadow({}, http)
    on_summary, on_store, logs = run_shadow({"GHEYMAT_SIGNAL_SHADOW": "1"}, http)
    assert http.calls > 0
    assert len([m for m in logs if m.startswith("ai: signal shadow")]) == 1
    assert on_summary == off_summary
    assert on_store.writes == off_store.writes and on_store.docs == off_store.docs


def test_shadow_failure_logs_skip_and_keeps_summary(monkeypatch):
    def boom(*_a, **_k):
        raise ValueError("secret detail")
    monkeypatch.setattr(ai.signal_shadow, "score", boom)
    _, _, logs = run_shadow({"GHEYMAT_SIGNAL_SHADOW": "1"}, CsvHttp())
    assert "ai: signal shadow skipped: ValueError" in logs
    assert not any("secret detail" in m for m in logs)
    assert any(m.startswith("ai: 1 forecasts") for m in logs)


ARCHIVE_FILE = pathlib.Path("forecast-log.bin")
MASTER = bytes(range(32))
KEY_B64 = base64.b64encode(MASTER).decode()


@pytest.fixture(autouse=True)
def key_env(monkeypatch):
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", base64.b64encode(MASTER).decode())
    monkeypatch.setattr(ai.forecast_track, "_warned", False)


def stub_points(end, start=date(2026, 11, 1)):
    return [{"date": (start + timedelta(days=i)).isoformat(), "price": float(100 + i)} for i in range((end - start).days + 1)]


def stub_build(low_factor=0.95, high_factor=1.05, withhold=()):
    def build(code, points, today, generated_at, history_close=None, signal_ctx=None):
        if code in withhold:
            return None, "history"
        last = points[-1]
        basis = date.fromisoformat(last["date"])
        price = last["price"]
        return {"code": code, "generatedAt": generated_at, "basis": {"date": last["date"], "price": price},
                "horizonDays": 7, "target": (basis + timedelta(days=7)).isoformat(),
                "likely": round(price, 2), "low": round(price * low_factor, 2), "high": round(price * high_factor, 2),
                "method": "stub-method", "track": [], "signals": []}, None
    return build


def archive_records(root):
    ft = ai.forecast_track
    return ft._decrypt(headline_log.derive(MASTER, ft.INFO), (root / ARCHIVE_FILE).read_bytes())


def published_entry(day):
    target = (date.fromisoformat(day) + timedelta(days=7)).isoformat()
    return {"basisDate": day, "target": target, "likely": 100.0, "low": 90.0, "high": 110.0,
            "actual": 101.0, "hit": True}


def test_a_target_close_resolves_into_the_published_track(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    first = daily_from({"usd": stub_points(date(2026, 11, 8))})
    ai.publish(first, store.write, store.load, NOW, archive_root=tmp_path, log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"]["track"] == []
    assert archive_records(tmp_path)[0]["codes"]["usd"]["actual"] is None
    second = daily_from({"usd": stub_points(date(2026, 11, 16))})
    ai.publish(second, store.write, store.load, NOW + timedelta(days=7), archive_root=tmp_path, log=lambda *_: None)
    doc = store.docs["v1/ai/forecast/usd"]
    assert doc["basis"]["date"] == "2026-11-16"
    assert doc["track"] == [{"basisDate": "2026-11-08", "target": "2026-11-15", "likely": 107.0, "low": 101.65,
                             "high": 112.35, "actual": 114.0, "hit": False}]
    saved = {r["date"]: r for r in archive_records(tmp_path)}
    assert saved["2026-11-08"]["codes"]["usd"]["actualDate"] == "2026-11-15"
    assert saved["2026-11-16"]["codes"]["usd"]["actual"] is None


def test_restated_history_leaves_the_entry_and_the_published_track_identical(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    quiet = lambda *_: None
    ai.publish(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW,
               archive_root=tmp_path, log=quiet)
    ai.publish(daily_from({"usd": stub_points(date(2026, 11, 16))}), store.write, store.load,
               NOW + timedelta(days=7), archive_root=tmp_path, log=quiet)
    track = store.docs["v1/ai/forecast/usd"]["track"]
    entry_before = archive_records(tmp_path)[0]
    restated = stub_points(date(2026, 11, 17))
    for p in restated:
        if p["date"] == "2026-11-15":
            p["price"] = 108.0
    ai.publish(daily_from({"usd": restated}), store.write, store.load, NOW + timedelta(days=8),
               archive_root=tmp_path, log=quiet)
    assert store.docs["v1/ai/forecast/usd"]["basis"]["date"] == "2026-11-17"
    assert store.docs["v1/ai/forecast/usd"]["track"] == track
    assert archive_records(tmp_path)[0] == entry_before


def test_same_basis_rebuild_keeps_the_first_published_values_and_skips_the_write(tmp_path, monkeypatch):
    store = Store()
    daily = daily_from({"usd": stub_points(date(2026, 11, 8))})
    quiet = lambda *_: None
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    ai.publish(daily, store.write, store.load, NOW, archive_root=tmp_path, log=quiet)
    first = archive_records(tmp_path)
    calls = []
    real = ai.forecast_track._write_atomic
    monkeypatch.setattr(ai.forecast_track, "_write_atomic", lambda *a, **k: calls.append(1) or real(*a, **k))
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build(0.5, 2.0))
    summary = ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=6), archive_root=tmp_path, log=quiet)
    assert summary["rebuilt"] == 1
    assert store.docs["v1/ai/forecast/usd"]["low"] == 53.5
    assert calls == [] and archive_records(tmp_path) == first


def test_archive_is_written_once_per_publish(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    calls = []
    real = ai.forecast_track._write_atomic
    monkeypatch.setattr(ai.forecast_track, "_write_atomic", lambda *a, **k: calls.append(1) or real(*a, **k))
    store = Store()
    pts = stub_points(date(2026, 11, 8))
    ai.publish(daily_from({"aaa": pts, "bbb": pts, "ccc": pts}), store.write, store.load, NOW,
               archive_root=tmp_path, log=lambda *_: None)
    assert len(calls) == 1
    assert sorted(archive_records(tmp_path)[0]["codes"]) == ["aaa", "bbb", "ccc"]


def test_run_step_logs_withheld_reason_counts(monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build(withhold=("bad", "worse")))
    pts = stub_points(date(2026, 11, 8))
    store = Store()
    logs = []
    ai.run_step(daily_from({"bad": pts, "worse": pts, "good": pts}), store.write, store.load, NOW,
                log=logs.append, env={})
    assert "ai: withheld history=2" in logs
    assert not any("bad" in line or "worse" in line for line in logs)
    logs.clear()
    ai.run_step(daily_from({"good": pts}), store.write, store.load, NOW + timedelta(minutes=6),
                log=logs.append, env={})
    assert not any(line.startswith("ai: withheld") for line in logs)


def test_withheld_code_logs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build(withhold=("bad",)))
    store = Store()
    pts = stub_points(date(2026, 11, 8))
    summary = ai.publish(daily_from({"bad": pts}), store.write, store.load, NOW, archive_root=tmp_path,
                         log=lambda *_: None)
    assert summary["withheld"] == {"bad": "history"}
    assert not (tmp_path / ARCHIVE_FILE).exists()
    ai.publish(daily_from({"bad": pts, "good": pts}), store.write, store.load, NOW, archive_root=tmp_path,
               log=lambda *_: None)
    assert list(archive_records(tmp_path)[0]["codes"]) == ["good"]


def test_without_an_archive_root_the_previous_track_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    store.docs["v1/ai/forecast/usd"] = {"method": "old", "basis": {"date": "2026-11-01", "price": 100.0},
                                        "track": [published_entry("2026-10-25")]}
    logs = []
    ai.publish(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW, log=logs.append)
    assert store.docs["v1/ai/forecast/usd"]["track"] == [published_entry("2026-10-25")]
    assert logs == []
    assert not (tmp_path / "archive").exists()


def test_corrupt_archive_never_shrinks_the_published_track(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    (tmp_path / ARCHIVE_FILE).write_bytes(b"garbage")
    store = Store()
    previous = [published_entry("2026-11-01"), published_entry("2026-10-25")]
    store.docs["v1/ai/forecast/usd"] = {"method": "old", "basis": {"date": "2026-11-01", "price": 100.0},
                                        "track": previous}
    ai.publish(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW,
               archive_root=tmp_path, log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"]["track"] == previous


def test_a_track_failure_still_publishes_the_forecast(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())

    def boom(*_args):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(ai.forecast_track, "resolve_pending", boom)
    store = Store()
    logs = []
    pts = stub_points(date(2026, 11, 8))
    summary = ai.publish(daily_from({"aaa": pts, "bbb": pts}), store.write, store.load, NOW, archive_root=tmp_path,
                         log=logs.append)
    assert summary["published"] == ["aaa", "bbb"] and summary["rebuilt"] == 2
    assert store.docs["v1/ai/forecast/aaa"]["likely"] == 107.0 and store.docs["v1/ai/forecast/aaa"]["track"] == []
    assert logs == ["ai: track skipped: RuntimeError"] * 2
    assert set(archive_records(tmp_path)[0]["codes"]) == {"aaa", "bbb"}


def test_run_step_keeps_the_log_out_of_the_published_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    monkeypatch.setattr(ai.gheymat_news, "publish", lambda *a, **k: None)
    store = Store()
    state = tmp_path / "state"
    out = tmp_path / "out"
    ai.run_step(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW,
                log=lambda *_: None, env={"GHEYMAT_STATE_DIR": str(state), "GHEYMAT_PAYLOAD_KEY": KEY_B64}, archive_root=out)
    assert (state / ARCHIVE_FILE).exists()
    assert not (out / ARCHIVE_FILE).exists()


def test_run_step_threads_the_archive_root_and_log_into_the_track(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    monkeypatch.setattr(ai.gheymat_news, "publish", lambda *a, **k: None)
    store = Store()
    logs = []
    ai.run_step(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW, log=logs.append,
                env={"GHEYMAT_STATE_DIR": str(tmp_path), "GHEYMAT_PAYLOAD_KEY": KEY_B64}, archive_root=tmp_path / "out")
    assert archive_records(tmp_path)[0]["codes"]["usd"]["target"] == "2026-11-15"


def seed_forecast(store, monkeypatch, basis_end=date(2026, 11, 8), **build_kwargs):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build(**build_kwargs))
    monkeypatch.setattr(ai.gheymat_blend, "expected_methods", lambda ctx: {"stub-method"})
    daily = daily_from({"usd": stub_points(basis_end)})
    ai.publish(daily, store.write, store.load, NOW, log=lambda *_: None)
    return daily


def test_rebuild_publishes_confidence_from_live_price(monkeypatch):
    store = Store()
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    ai.publish(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW,
               live_prices={"usd": 150.0}, log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"]["confidence"] == {"level": "low", "reasons": ["band-broken"]}


def test_rebuild_without_live_prices_is_normal(monkeypatch):
    store = Store()
    seed_forecast(store, monkeypatch)
    assert store.docs["v1/ai/forecast/usd"]["confidence"] == {"level": "normal", "reasons": []}


def test_reuse_changes_only_confidence(monkeypatch):
    store = Store()
    daily = seed_forecast(store, monkeypatch)
    before = store.docs["v1/ai/forecast/usd"]
    summary = ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=6),
                         live_prices={"usd": 150.0}, log=lambda *_: None)
    after = store.docs["v1/ai/forecast/usd"]
    assert summary["resealed"] == 1 and summary["rebuilt"] == 0
    assert after["generatedAt"] == before["generatedAt"]
    assert after["confidence"] == {"level": "low", "reasons": ["band-broken"]}
    assert {k: v for k, v in after.items() if k != "confidence"} == {k: v for k, v in before.items() if k != "confidence"}


def test_reuse_with_unchanged_confidence_republishes_identical_doc(monkeypatch):
    store = Store()
    daily = seed_forecast(store, monkeypatch)
    before = store.docs["v1/ai/forecast/usd"]
    ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=6), live_prices={"usd": 107.0}, log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"] == before


def test_reuse_keeps_sticky_reason_after_price_returns(monkeypatch):
    store = Store()
    daily = seed_forecast(store, monkeypatch)
    ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=6), live_prices={"usd": 150.0}, log=lambda *_: None)
    ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=12), live_prices={"usd": 107.0}, log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"]["confidence"]["reasons"] == ["band-broken"]
    ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=18), log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"]["confidence"]["reasons"] == ["band-broken"]


def test_new_basis_starts_clean(monkeypatch):
    store = Store()
    seed_forecast(store, monkeypatch)
    ai.publish(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW + timedelta(minutes=6),
               live_prices={"usd": 150.0}, log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"]["confidence"]["reasons"] == ["band-broken"]
    ai.publish(daily_from({"usd": stub_points(date(2026, 11, 9))}), store.write, store.load, NOW + timedelta(days=1),
               live_prices={"usd": 110.0}, log=lambda *_: None)
    assert store.docs["v1/ai/forecast/usd"]["confidence"] == {"level": "normal", "reasons": []}


def test_previous_document_without_confidence_gains_it_without_a_rebuild(monkeypatch):
    store = Store()
    daily = seed_forecast(store, monkeypatch)
    legacy = dict(store.docs["v1/ai/forecast/usd"])
    del legacy["confidence"]
    store.docs["v1/ai/forecast/usd"] = legacy
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build(0.5, 2.0))
    summary = ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=6), log=lambda *_: None)
    after = store.docs["v1/ai/forecast/usd"]
    assert summary["resealed"] == 1 and summary["rebuilt"] == 0
    assert after["confidence"] == {"level": "normal", "reasons": []}
    assert after["low"] == legacy["low"] and after["generatedAt"] == legacy["generatedAt"]


def test_confidence_failure_still_publishes(monkeypatch):
    store = Store()
    logs = []
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    monkeypatch.setattr(ai.gheymat_blend, "expected_methods", lambda ctx: {"stub-method"})
    monkeypatch.setattr(ai.forecast_confidence, "build_confidence", lambda *a, **k: 1 / 0)
    daily = daily_from({"usd": stub_points(date(2026, 11, 8))})
    ai.publish(daily, store.write, store.load, NOW, live_prices={"usd": 150.0}, log=logs.append)
    assert store.docs["v1/ai/forecast/usd"]["confidence"] == {"level": "normal", "reasons": []}
    assert "ai: confidence skipped: ZeroDivisionError" in logs
    before = dict(store.docs["v1/ai/forecast/usd"])
    summary = ai.publish(daily, store.write, store.load, NOW + timedelta(minutes=6), live_prices={"usd": 150.0}, log=logs.append)
    assert summary["resealed"] == 1 and store.docs["v1/ai/forecast/usd"] == before


def test_brief_and_summary_are_unchanged_by_confidence(monkeypatch):
    store = Store()
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    summary = ai.publish(daily_from({"usd": stub_points(date(2026, 11, 8))}), store.write, store.load, NOW,
                         live_prices={"usd": 150.0}, log=lambda *_: None)
    assert set(summary) == {"published", "rebuilt", "resealed", "withheld"}
    assert set(store.docs["v1/ai/brief"]) == {"generatedAt", "en", "fa", "cards", "forecastCodes"}


def test_run_step_passes_live_prices_through(monkeypatch):
    seen = []
    monkeypatch.setattr(ai, "publish", lambda *a, **k: seen.append(k.get("live_prices")) or
                        {"published": [], "rebuilt": 0, "resealed": 0, "withheld": {}})
    monkeypatch.setattr(ai.gheymat_news, "publish", lambda *a, **k: None)
    ai.run_step({"codes": {}}, lambda *_: None, lambda *_: None, NOW, log=lambda *_: None, live_prices={"usd": 1.0})
    assert seen == [{"usd": 1.0}]


def series_ending(prices, end=date(2026, 11, 8)):
    start = end - timedelta(days=len(prices) - 1)
    return [{"date": (start + timedelta(days=i)).isoformat(), "price": float(p)} for i, p in enumerate(prices)]


def brief_of(points_by_code, news_ids=()):
    store = Store()
    ai.fc.build_forecast, saved = stub_build(), ai.fc.build_forecast
    try:
        ai.publish(daily_from(points_by_code), store.write, store.load, NOW, news_ids=news_ids, log=lambda *_: None)
    finally:
        ai.fc.build_forecast = saved
    return store.docs["v1/ai/brief"]


def test_forecast_cards_follow_the_fixed_priority_then_the_largest_move():
    moves = {"btc": (100, 101), "cad": (100, 110), "chf": (100, 80), "usd": (100, 100.5), "aud": (100, 110),
             "eur": (100, 101), "xyz": (100, 100), "gram": (100, 103)}
    brief = brief_of({c: series_ending(list(v)) for c, v in moves.items()})
    assert [c["code"] for c in brief["cards"]] == ["usd", "eur", "gram", "btc", "chf", "aud", "cad", "xyz"]
    assert brief["forecastCodes"] == sorted(moves)


def test_news_cards_are_the_first_three_of_the_given_order():
    brief = brief_of({"usd": series_ending([100, 101])}, news_ids=["a", "b", "c", "d"])
    assert [c for c in brief["cards"] if c["kind"] == "news"] == [{"kind": "news", "id": i} for i in "abc"]
    assert brief["cards"][0] == {"kind": "forecast", "code": "usd"}


def test_brief_adds_a_record_sentence_when_the_last_close_is_the_highest():
    brief = brief_of({"usd": series_ending(RECORD)})
    assert brief["en"] == "The dollar closed at a record high. Next-week estimates are ready for 1 currencies."
    assert brief["fa"].startswith("دلار در بالاترین قیمت پایانی خود بسته شد. ") and "1" not in brief["fa"]


@pytest.mark.parametrize("prices,en,fa", [
    ([200, 100, 100, 100, 100, 100, 100, 100, 104], "The dollar rose sharply this week.", "دلار این هفته به‌شدت بالا رفت."),
    ([50, 100, 100, 100, 100, 100, 100, 100, 96], "The dollar fell sharply this week.", "دلار این هفته به‌شدت پایین آمد."),
])
def test_brief_adds_a_weekly_move_sentence(prices, en, fa):
    brief = brief_of({"usd": series_ending(prices)})
    assert brief["en"].startswith(en + " Next-week") and brief["fa"].startswith(fa + " ")


def test_brief_text_is_unchanged_without_a_record_or_a_sharp_week():
    brief = brief_of({"usd": series_ending([200, 100, 100, 100, 100, 100, 100, 100, 101])})
    assert brief["en"] == "Next-week estimates are ready for 1 currencies."
    brief = brief_of({"usd": series_ending([200, 100, 101])})
    assert brief["en"] == "Next-week estimates are ready for 1 currencies."
    assert set(brief) == {"generatedAt", "en", "fa", "cards", "forecastCodes"}


def test_run_news_returns_the_score_order_and_falls_back_to_ids(monkeypatch):
    doc = {"ids": ["a", "b", "c"], "top": ["c", "a", "b"], "skipped": False, "new": 0, "dropped": 0, "in": 0, "out": 0}
    monkeypatch.setattr(ai.gheymat_news, "publish", lambda *a, **k: doc)
    assert ai.run_news(lambda *_: None, lambda *_: None, NOW, log=lambda *_: None) == ["c", "a", "b"]
    monkeypatch.setattr(ai.gheymat_news, "publish", lambda *a, **k: {**doc, "top": None})
    assert ai.run_news(lambda *_: None, lambda *_: None, NOW, log=lambda *_: None) == ["a", "b", "c"]
    monkeypatch.setattr(ai.gheymat_news, "publish", lambda *a, **k: {"ids": ["a"], "skipped": True})
    assert ai.run_news(lambda *_: None, lambda *_: None, NOW, log=lambda *_: None) == ["a"]


RECORD = [90] * 300 + [100, 101, 102, 150]
SHARP_UP = [200, 100, 100, 100, 100, 100, 100, 100, 104]
FLAT = [200, 100, 100, 100, 100, 100, 100, 100, 101]


def test_brief_adds_record_sentences_for_gram_and_emami():
    brief = brief_of({"gram": series_ending(RECORD)})
    assert brief["en"].startswith("Gold (18k, per gram) closed at a record high. Next-week")
    assert brief["fa"].startswith("طلای ۱۸ عیار در بالاترین قیمت پایانی خود بسته شد. ")
    brief = brief_of({"emami": series_ending(RECORD)})
    assert brief["en"].startswith("The Emami coin closed at a record high. Next-week")
    assert brief["fa"].startswith("سکه امامی در بالاترین قیمت پایانی خود بسته شد. ")


@pytest.mark.parametrize("code,prices,en,fa", [
    ("gram", SHARP_UP, "Gold (18k, per gram) rose sharply this week.", "طلای ۱۸ عیار این هفته به‌شدت بالا رفت."),
    ("gram", [50, 100, 100, 100, 100, 100, 100, 100, 96], "Gold (18k, per gram) fell sharply this week.", "طلای ۱۸ عیار این هفته به‌شدت پایین آمد."),
    ("emami", SHARP_UP, "The Emami coin rose sharply this week.", "سکه امامی این هفته به‌شدت بالا رفت."),
    ("emami", [50, 100, 100, 100, 100, 100, 100, 100, 96], "The Emami coin fell sharply this week.", "سکه امامی این هفته به‌شدت پایین آمد."),
])
def test_brief_adds_weekly_move_sentences_for_gram_and_emami(code, prices, en, fa):
    brief = brief_of({code: series_ending(prices)})
    assert brief["en"].startswith(en + " Next-week") and brief["fa"].startswith(fa + " ")


def test_brief_keeps_at_most_two_sentences_in_usd_gram_emami_order():
    brief = brief_of({c: series_ending(RECORD) for c in ("usd", "gram", "emami")})
    assert brief["en"].startswith(
        "The dollar closed at a record high. Gold (18k, per gram) closed at a record high. Next-week")
    assert "Emami" not in brief["en"] and "امامی" not in brief["fa"]
    brief = brief_of({"gram": series_ending(RECORD), "emami": series_ending(SHARP_UP)})
    assert brief["en"].startswith(
        "Gold (18k, per gram) closed at a record high. The Emami coin rose sharply this week. Next-week")
    brief = brief_of({"usd": series_ending(FLAT), "emami": series_ending(RECORD)})
    assert brief["en"].startswith("The Emami coin closed at a record high. Next-week")


def test_gram_and_emami_sentences_are_number_free_and_keys_unchanged():
    brief = brief_of({c: series_ending(RECORD) for c in ("gram", "emami")})
    lead = brief["fa"].split(" برآورد")[0]
    lead_en = brief["en"].split(" Next-week")[0].replace("18k", "")
    assert not any(ch in "0123456789" for ch in lead_en + lead)
    assert set(brief) == {"generatedAt", "en", "fa", "cards", "forecastCodes"}


def test_no_sentence_for_gram_or_emami_without_a_record_or_sharp_week():
    brief = brief_of({"gram": series_ending(FLAT), "emami": series_ending([200, 100, 101])})
    assert brief["en"] == "Next-week estimates are ready for 2 currencies."


def test_short_series_never_claims_a_record():
    brief = brief_of({"usd": series_ending([100, 101, 102, 150])})
    assert "record" not in brief["en"]


def test_gram_record_comes_from_the_history_document_when_daily_has_no_gram():
    store = Store()
    store.write("v1/history/gram", {"code": "gram", "days": 304, "points": series_ending(RECORD)})
    ai.fc.build_forecast, saved = stub_build(), ai.fc.build_forecast
    try:
        ai.publish(daily_from({"usd": series_ending(FLAT)}), store.write, store.load, NOW, log=lambda *_: None)
    finally:
        ai.fc.build_forecast = saved
    assert store.load("v1/ai/brief")["en"].startswith("Gold (18k, per gram) closed at a record high.")


def test_short_gram_history_gives_no_record():
    store = Store()
    store.write("v1/history/gram", {"code": "gram", "days": 4, "points": series_ending([100, 101, 102, 150])})
    ai.fc.build_forecast, saved = stub_build(), ai.fc.build_forecast
    try:
        ai.publish(daily_from({"usd": series_ending(FLAT)}), store.write, store.load, NOW, log=lambda *_: None)
    finally:
        ai.fc.build_forecast = saved
    assert "Gold" not in store.load("v1/ai/brief")["en"]


def test_crypto_codes_forecast_from_their_history_without_touching_cards_or_counts():
    store = Store()
    store.write("v1/history/btc", {"code": "btc", "points": tf.walk(seed=7)})
    store.write("v1/history/doge", {"code": "doge", "points": [{**p, "price": p["price"] / 1e6} for p in tf.walk(seed=7)]})
    store.write("v1/history/shib", {"code": "shib", "points": [{**p, "price": p["price"] / 1e10} for p in tf.walk(seed=7)]})
    store.write("v1/history/usdc", {"code": "usdc", "points": tf.walk(seed=7)})
    daily = daily_from({"usd": tf.walk(seed=7)})
    summary = ai.publish(daily, store.write, store.load, NOW, crypto_codes=("btc", "doge", "shib", "sol", "usdc"))
    assert summary["published"] == ["usd", "btc", "doge"]
    assert summary["withheld"]["shib"] == "below-display-precision"
    assert summary["withheld"]["usdc"] == "pegged"
    brief = store.docs["v1/ai/brief"]
    assert brief["forecastCodes"] == ["usd", "btc", "doge"]
    assert brief["cards"] == [{"kind": "forecast", "code": "usd"}]
    assert brief["en"].endswith(ai.brief_text(1)[0])
    doc = store.docs["v1/ai/forecast/doge"]
    assert 0 < doc["low"] <= doc["likely"] <= doc["high"] < 1


def test_crypto_has_its_own_budget_so_currencies_are_never_starved():
    store = Store()
    store.write("v1/history/btc", {"code": "btc", "points": tf.walk(seed=7)})
    ticks = iter([0, 0, 0, 500])
    summary = ai.publish(daily_from({"usd": tf.walk(seed=7)}), store.write, store.load, NOW,
                         clock=lambda: next(ticks, 500), crypto_codes=("btc",))
    assert summary["published"] == ["usd"] and summary["withheld"] == {"btc": "budget"}


def test_live_crypto_prices_follow_each_rows_quote():
    import gheymat_snapshot
    rates = [{"code": "btc", "kind": "crypto", "quote": "usd", "price": 100.0, "sell": None},
             {"code": "eth", "kind": "crypto", "quote": "toman", "price": 5, "sell": None},
             {"code": "usd", "kind": "currency", "quote": "toman", "sell": 9}]
    assert gheymat_snapshot.crypto_prices_for(rates) == {"btc": 100.0, "eth": 5.0}


def quiet(*_):
    pass


def run_usd(store, root, end, day=0, **kwargs):
    return ai.publish(daily_from({"usd": stub_points(end)}), store.write, store.load, NOW + timedelta(days=day),
                      archive_root=root, log=quiet, **kwargs)


def put_history(store, end, scale=1.0):
    points = [{"date": p["date"], "price": p["price"] * scale} for p in stub_points(end)]
    store.write("v1/history/btc", {"code": "btc", "points": points})


def run_btc(store, root, day=0):
    return ai.publish(daily_from({}), store.write, store.load, NOW + timedelta(days=day), archive_root=root,
                      log=quiet, crypto_codes=("btc",))


def saved_entries(root, code):
    return {r["date"]: r["codes"][code] for r in archive_records(root) if code in r["codes"]}


def test_a_matured_entry_is_scored_while_the_code_is_withheld(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    run_usd(store, tmp_path, date(2026, 11, 8))
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build(withhold=("usd",)))
    summary = run_usd(store, tmp_path, date(2026, 11, 16), day=7)
    saved = saved_entries(tmp_path, "usd")
    assert summary["withheld"] == {"usd": "history"}
    assert list(saved) == ["2026-11-08"] and saved["2026-11-08"]["actual"] == 114.0


def test_a_matured_entry_is_scored_while_the_code_is_over_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    run_usd(store, tmp_path, date(2026, 11, 8))
    summary = run_usd(store, tmp_path, date(2026, 11, 16), day=7, budget_seconds=-1.0)
    assert summary["withheld"] == {"usd": "budget"}
    assert saved_entries(tmp_path, "usd")["2026-11-08"]["actual"] == 114.0


def test_a_matured_crypto_entry_is_scored_while_over_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    put_history(store, date(2026, 11, 8))
    run_btc(store, tmp_path)
    put_history(store, date(2026, 11, 16))
    monkeypatch.setattr(ai, "CRYPTO_BUDGET_SECONDS", -1.0)
    summary = run_btc(store, tmp_path, day=7)
    assert summary["withheld"] == {"btc": "budget"}
    assert saved_entries(tmp_path, "btc")["2026-11-08"]["actual"] == 114.0


def test_crypto_is_recorded_and_scored_but_publishes_no_track(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    put_history(store, date(2026, 11, 8))
    run_btc(store, tmp_path)
    keys = set(store.docs["v1/ai/forecast/btc"])
    assert saved_entries(tmp_path, "btc")["2026-11-08"]["actual"] is None
    put_history(store, date(2026, 11, 16))
    run_btc(store, tmp_path, day=7)
    doc = store.docs["v1/ai/forecast/btc"]
    assert doc["track"] == [] and set(doc) == keys
    assert saved_entries(tmp_path, "btc")["2026-11-08"]["actual"] == 114.0


def test_a_resealed_sub_unit_crypto_forecast_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    monkeypatch.setattr(ai.gheymat_blend, "expected_methods", lambda ctx: {"stub-method"})
    store = Store()
    put_history(store, date(2026, 11, 8), scale=0.001)
    run_btc(store, None)
    summary = run_btc(store, tmp_path)
    assert summary["resealed"] == 1
    assert saved_entries(tmp_path, "btc")["2026-11-08"]["basis"] == 107.0 * 0.001


def test_a_crypto_entry_is_scored_below_display_precision(tmp_path, monkeypatch):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    store = Store()
    put_history(store, date(2026, 11, 8))
    run_btc(store, tmp_path)
    put_history(store, date(2026, 11, 16), scale=1e-6)
    summary = run_btc(store, tmp_path, day=7)
    assert summary["withheld"] == {"btc": "below-display-precision"}
    assert saved_entries(tmp_path, "btc")["2026-11-08"]["actual"] == 114.0 * 1e-6


@pytest.mark.parametrize("sealing,publishing", [(False, False), (True, False), (False, True)])
def test_coin_hooks_run_only_behind_their_switches(tmp_path, monkeypatch, sealing, publishing):
    monkeypatch.setattr(ai.fc, "build_forecast", stub_build())
    monkeypatch.setattr(ai.fc, "COIN_SEALING_ENABLED", sealing)
    monkeypatch.setattr(ai.fc, "COIN_FORECASTS_ENABLED", publishing)
    pts = stub_points(date(2026, 11, 8))
    monkeypatch.setattr(ai.metal_closes, "joined", lambda *a, **k: {"azadi": pts})
    store = Store()
    summary = ai.publish(daily_from({"usd": pts}), store.write, store.load, NOW, archive_root=tmp_path,
                         log=lambda *_: None)
    assert ("v1/ai/forecast/azadi" in store.docs) is publishing
    assert ("coins" in archive_records(tmp_path)[0]) is (sealing or publishing)
    assert summary["published"] == ["usd"]


def test_publish_keeps_the_order_of_its_reads_and_writes(monkeypatch):
    events = []

    def note(name, code, result=None):
        events.append(f"{name} {code}")
        return result

    build = stub_build(withhold=("ccc",))
    track = ai.forecast_track
    monkeypatch.setattr(ai.fc, "build_forecast", lambda code, *a, **k: note("build", code, build(code, *a, **k)))
    monkeypatch.setattr(ai.gheymat_blend, "expected_methods", lambda ctx: {"stub-method"})
    monkeypatch.setattr(ai.forecast_confidence, "safe_confidence", lambda doc, *a: note("confidence", doc["code"]))
    monkeypatch.setattr(track, "score_code", lambda state, code, *a: note("score", code))
    monkeypatch.setattr(track, "build_track", lambda state, code, *a: note("track", code, []))
    monkeypatch.setattr(track, "record_forecast", lambda state, doc, log: note("record", doc["code"]))
    monkeypatch.setattr(track, "flush", lambda *a: note("flush", "all"))
    monkeypatch.setattr(ai, "publish_coins", lambda *a: note("coins", "all"))
    monkeypatch.setattr(ai, "safe_summary", lambda *a: note("summary", "all", {}))
    pts = stub_points(date(2026, 11, 8))
    store = Store()
    put_history(store, date(2026, 11, 8))
    store.write("v1/ai/forecast/aaa", build("aaa", pts, None, "earlier")[0])
    summary = ai.publish(daily_from({"aaa": pts, "bbb": pts, "ccc": pts}),
                         lambda logical, doc: note("write", logical[3:], store.write(logical, doc)),
                         lambda logical: note("load", logical[3:], store.load(logical)),
                         NOW, clock=lambda: note("clock", "now", 0.0), log=quiet, crypto_codes=("btc",))
    assert summary == {"published": ["aaa", "bbb", "btc"], "rebuilt": 2, "resealed": 1, "withheld": {"ccc": "history"}}
    assert events == [
        "clock now",
        "clock now", "score aaa", "load ai/forecast/aaa", "confidence aaa", "write ai/forecast/aaa", "record aaa",
        "clock now", "score bbb", "load ai/forecast/bbb", "build bbb", "track bbb", "confidence bbb",
        "write ai/forecast/bbb", "record bbb",
        "clock now", "score ccc", "load ai/forecast/ccc", "build ccc",
        "clock now", "clock now", "load history/btc", "score btc", "load ai/forecast/btc", "build btc",
        "confidence btc", "write ai/forecast/btc", "record btc",
        "coins all", "flush all",
        "load history/usd", "load history/gram", "load history/emami", "load ai/brief", "summary all", "write ai/brief",
    ]
