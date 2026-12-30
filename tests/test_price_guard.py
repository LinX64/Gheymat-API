import base64
import importlib
import json
import time
from datetime import datetime

import pytest

import feed_guard
import feed_publish
import feed_sources
from test_live_first import INSTRUMENTS, NOW, clean_env, iso, mod, run_main
from values import flag_icon

CODES = ["usd", "eur", "gbp", "chf", "cad", "aud", "jpy"]
KEY = base64.b64encode(b"k" * 32).decode("ascii")


@pytest.fixture(autouse=True)
def no_ticker(monkeypatch):
    monkeypatch.setattr(feed_sources.usd_ticker, "fetch", lambda session, stats: {})
    monkeypatch.setattr(feed_publish, "SEALER", None)


def base_level(code):
    return 100000 + CODES.index(code) * 1000 if code in CODES else 500000


def row(code, factor=1.0):
    ins = next(i for i in INSTRUMENTS if i["code"] == code)
    out = {"code": code, "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"],
           "buy": None, "sell": None, "price": None, "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"],
           "computed": False, "buyRaw": None, "sellRaw": None}
    level = round(base_level(code) * factor)
    if ins["kind"] == "currency":
        out["buy"], out["sell"] = level - 10, level
    else:
        out["price"] = float(level)
    return out


def kept(published):
    return published | {"icon": flag_icon(published["flag"])}


def source(name, factors, codes=CODES):
    return {"source": name, "rates": [row(c, factors.get(c, 1.0)) for c in codes],
            "fetchedAt": iso(1), "sourceModified": iso(1)}


def publish(monkeypatch, tmp_path, live, primary, previous=CODES, mode="live-first", codes=CODES,
            min_direct=1, args=(), expected=0, primary_codes=None, calls=None, key=None):
    monkeypatch.setenv("GHEYMAT_ORDER", mode)
    by = {"bonbast": source("bonbast", live, codes)}
    if primary is not None:
        by["hansha"] = source("hansha", primary, codes if primary_codes is None else primary_codes)
    ran = run_main(monkeypatch, tmp_path, lambda order: [by[n] for n in order if n in by], args, min_direct)
    if key:
        monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", key)
    if calls is not None:
        calls.append(ran)
    out = tmp_path / "out" / "v1"
    if previous:
        out.mkdir(parents=True, exist_ok=True)
        doc = {"fetchedAt": iso(9), "source": "hansha", "rates": [row(c) for c in previous]}
        (out / "latest").write_text(json.dumps(doc), encoding="utf-8")
    assert mod.main() == expected
    if expected:
        return None
    return {r["code"]: r for r in json.loads((out / "latest").read_text(encoding="utf-8"))["rates"]}


def level(rates, code):
    return rates[code]["sell"] or rates[code]["price"]


MODES = pytest.mark.parametrize("mode", ["live-first", "default"])


@MODES
@pytest.mark.parametrize("factor", [0.1, 0.01, 10.0])
def test_primary_unit_error_publishes_the_value_near_the_last_one(monkeypatch, tmp_path, mode, factor):
    rates = publish(monkeypatch, tmp_path, {}, {"usd": factor, "gbp": factor}, mode=mode)
    assert level(rates, "usd") == base_level("usd")
    assert level(rates, "gbp") == base_level("gbp")


@MODES
def test_live_unit_error_publishes_the_primary_value(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {"usd": 0.1, "gbp": 10.0}, {}, mode=mode)
    assert level(rates, "usd") == base_level("usd")
    assert level(rates, "gbp") == base_level("gbp")


@MODES
def test_price_only_row_is_guarded(monkeypatch, tmp_path, mode):
    codes = CODES + ["gram"]
    rates = publish(monkeypatch, tmp_path, {}, {"gram": 0.1}, previous=codes, mode=mode, codes=codes)
    assert level(rates, "gram") == base_level("gram")


@MODES
def test_five_wild_codes_do_not_block_the_live_source(monkeypatch, tmp_path, mode):
    wild = dict.fromkeys(CODES[:6], 0.1)
    rates = publish(monkeypatch, tmp_path, {"jpy": 1.01}, wild, mode=mode)
    assert [level(rates, c) for c in CODES[:6]] == [base_level(c) for c in CODES[:6]]
    if mode == "live-first":
        assert level(rates, "jpy") == round(base_level("jpy") * 1.01)
        assert feed_sources._LIVE_RUN["kind"] is None


@MODES
def test_neither_near_the_last_value_keeps_the_previous_row(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {"usd": 100.0}, {"usd": 10.0}, mode=mode)
    assert rates["usd"] == kept(row("usd"))
    assert list(rates) == [i["code"] for i in INSTRUMENTS if i["code"] in CODES]


@MODES
@pytest.mark.parametrize("previous", [None, CODES[1:]])
def test_no_previous_value_omits_the_code(monkeypatch, tmp_path, mode, previous):
    rates = publish(monkeypatch, tmp_path, {}, {"usd": 0.1}, previous=previous, mode=mode)
    assert "usd" not in rates and level(rates, "eur") == base_level("eur")


@pytest.mark.parametrize("primary", [{}, dict.fromkeys(CODES[:5], 10.0)])
def test_live_wrong_on_many_codes_is_blocked_as_a_whole(monkeypatch, tmp_path, primary):
    live = dict.fromkeys(CODES[:5], 100.0) | {"gram": 0.1}
    rates = publish(monkeypatch, tmp_path, live, primary, codes=CODES + ["gram"], primary_codes=CODES)
    assert feed_sources._LIVE_RUN["kind"] == "diverge"
    assert "gram" not in rates
    assert [level(rates, c) for c in CODES] == [base_level(c) for c in CODES]


@pytest.mark.parametrize("previous", [None, CODES[5:]])
def test_unproven_live_rows_without_a_previous_value_block_the_source(monkeypatch, tmp_path, previous):
    rates = publish(monkeypatch, tmp_path, dict.fromkeys(CODES[:5], 0.1) | {"jpy": 1.01}, {}, previous=previous)
    assert feed_sources._LIVE_RUN["kind"] == "diverge"
    assert not set(CODES[:5]) & set(rates)
    assert level(rates, "jpy") == base_level("jpy")


def test_dropped_live_source_does_not_let_the_wild_primary_row_through(monkeypatch, tmp_path):
    moved = dict.fromkeys(CODES[1:6], 1.04)
    rates = publish(monkeypatch, tmp_path, moved, {"usd": 0.1})
    assert feed_sources._LIVE_RUN["kind"] == "diverge"
    assert rates["usd"] == kept(row("usd"))


@pytest.mark.parametrize("gap", [1.03, 1.06, 2.9])
def test_ordinary_gaps_are_unchanged(monkeypatch, tmp_path, gap):
    rates = publish(monkeypatch, tmp_path, {"usd": gap}, {}, mode="default")
    assert level(rates, "usd") == base_level("usd")
    rates = publish(monkeypatch, tmp_path, {"usd": gap}, {})
    assert level(rates, "usd") == (round(base_level("usd") * gap) if gap < 1.05 else base_level("usd"))


@MODES
def test_wild_eur_is_not_refetched_for_cross_rates(monkeypatch, tmp_path, mode):
    pivots = []
    monkeypatch.setenv("GHEYMAT_ORDER", mode)
    by = {"bonbast": source("bonbast", {"eur": 10.0}), "hansha": source("hansha", {})}
    calls = run_main(monkeypatch, tmp_path, lambda order: [by[n] for n in order])
    monkeypatch.setattr(feed_sources, "fetch_computed_rates", lambda s, rates, i: pivots.append(level({"eur": rates[0]}, "eur")) or [])
    out = tmp_path / "out" / "v1"
    out.mkdir(parents=True)
    (out / "latest").write_text(json.dumps({"fetchedAt": iso(9), "rates": [row(c) for c in CODES]}), encoding="utf-8")
    assert mod.main() == 0
    assert pivots == [base_level("eur")]
    assert len(calls["collect"]) == 1


def test_carried_row_adds_no_intraday_point_and_does_not_age_the_feed(monkeypatch, tmp_path):
    stamps = []
    for _ in range(2):
        publish(monkeypatch, tmp_path, {"usd": 100.0}, {"usd": 10.0}, previous=None if stamps else CODES)
        stamps.append(json.loads((tmp_path / "out" / "v1" / "latest").read_text(encoding="utf-8"))["fetchedAt"])
        time.sleep(1.1)
    assert stamps[1] >= stamps[0] > iso(5)
    assert not (tmp_path / "out" / "v1" / "intraday" / "usd").exists()
    assert (tmp_path / "out" / "v1" / "intraday" / "eur").exists()


def test_frozen_check_still_hashes_the_original_rows(monkeypatch):
    seen = []

    def fake(state, fp, mark, now):
        seen.append((fp, mark))
        return False, state
    monkeypatch.setattr(mod.live_guard, "frozen_check", fake)
    live, primary = source("bonbast", {}), source("hansha", {"usd": 0.1})
    results, replaced = feed_guard.apply_live_first_guards([live, primary], NOW, None, {"usd"})
    assert replaced == 0 and results[0] is live
    assert seen == [(mod.rates_fingerprint(live["rates"]), feed_guard.core_fingerprint(primary, INSTRUMENTS))]


@MODES
def test_rows_kept_from_an_older_publish_gain_their_icon(monkeypatch, tmp_path, mode):
    codes = CODES + ["gram"]
    wild = {"usd": 100.0, "gram": 100.0}
    rates = publish(monkeypatch, tmp_path, wild, {"usd": 10.0, "gram": 10.0}, previous=codes, codes=codes, mode=mode)
    assert rates["usd"] == kept(row("usd")) and rates["usd"]["icon"] == "/icons/flags/1/us.png"
    assert rates["gram"] == kept(row("gram")) and rates["gram"]["icon"] is None


@MODES
def test_kept_rows_count_toward_the_publish_floor(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {"usd": 100.0}, {"usd": 10.0}, mode=mode, min_direct=len(CODES))
    assert rates["usd"] == kept(row("usd"))


@MODES
def test_codes_without_a_previous_row_do_not_count_toward_the_floor(monkeypatch, tmp_path, mode):
    publish(monkeypatch, tmp_path, {"usd": 100.0}, {"usd": 10.0}, previous=CODES[1:], mode=mode,
            min_direct=len(CODES), expected=2)


def test_kept_row_is_not_recorded_as_a_close(monkeypatch, tmp_path):
    codes = CODES + ["gram"]
    closes, day = [], []
    live_close, metal_closes = importlib.import_module("live_close"), importlib.import_module("metal_closes")
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(mod, "load_daily", lambda out: {"codes": {c: {} for c in codes}})
    monkeypatch.setattr(mod.gheymat_ai, "run_step", lambda *a, **k: None)
    monkeypatch.setattr(metal_closes, "run", lambda state, rates, *a, **k: closes.extend(r["code"] for r in rates))
    monkeypatch.setattr(live_close, "day_hook", lambda env, now, prices, log: day.extend(prices))
    rates = publish(monkeypatch, tmp_path, {"usd": 100.0, "gram": 100.0}, {"usd": 10.0, "gram": 10.0},
                    previous=codes, codes=codes, args=("--ai",))
    assert {"usd", "gram"} <= set(rates)
    assert "eur" in closes and not {"usd", "gram"} & set(closes)
    assert "eur" in day and "usd" not in day


@MODES
def test_live_wild_while_primary_is_missing_keeps_the_last_row_then_recovers(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {"usd": 10.0}, None, mode=mode)
    assert level(rates, "usd") == base_level("usd")
    assert not (tmp_path / "out" / "v1" / "intraday" / "usd").exists()
    rates = publish(monkeypatch, tmp_path, {"usd": 10.0}, {}, previous=None, mode=mode)
    assert level(rates, "usd") == base_level("usd")


@MODES
def test_all_live_codes_wild_while_primary_is_missing_keep_the_last_rows_then_recover(monkeypatch, tmp_path, mode):
    live = dict.fromkeys(CODES, 10.0)
    rates = publish(monkeypatch, tmp_path, live, None, mode=mode)
    assert [level(rates, c) for c in CODES] == [base_level(c) for c in CODES]
    assert json.loads((tmp_path / "out" / "v1" / "latest").read_text(encoding="utf-8"))["source"] == "hansha"
    assert not any((tmp_path / "out" / "v1" / "intraday" / c).exists() for c in CODES)
    rates = publish(monkeypatch, tmp_path, live, {}, previous=None, mode=mode)
    assert [level(rates, c) for c in CODES] == [base_level(c) for c in CODES]


def test_primary_wild_for_two_iterations_after_a_divergence_block_keeps_the_last_row(monkeypatch, tmp_path):
    monkeypatch.setenv("GHEYMAT_LIVE_STATE", str(tmp_path / "live-state.json"))
    calls = []
    publish(monkeypatch, tmp_path, dict.fromkeys(CODES[:5], 100.0), {}, calls=calls)
    assert feed_sources._LIVE_RUN["kind"] == "diverge"
    for _ in range(2):
        rates = publish(monkeypatch, tmp_path, {}, {"usd": 0.1}, previous=None, calls=calls)
        assert level(rates, "usd") == base_level("usd")
    assert all(mod.LIVE_NAME not in call["collect"][0] for call in calls[1:])


@MODES
def test_wrong_last_price_recovers_once_both_sources_agree(monkeypatch, tmp_path, mode):
    out = tmp_path / "out" / "v1"
    out.mkdir(parents=True)
    wrong = [row(c, 10.0 if c == "usd" else 1.0) for c in CODES]
    (out / "latest").write_text(json.dumps({"fetchedAt": iso(9), "source": "hansha", "rates": wrong}), encoding="utf-8")
    rates = publish(monkeypatch, tmp_path, {"usd": 1.0}, {"usd": 1.0}, previous=None, mode=mode)
    assert level(rates, "usd") == base_level("usd")


@MODES
@pytest.mark.parametrize("code,live,primary", [("btc", {"btc": 10.0}, {}), ("eth", {}, {"eth": 10.0})])
def test_single_source_code_moving_more_than_3x_is_held(monkeypatch, tmp_path, mode, code, live, primary):
    codes = CODES + [code]
    rates = publish(monkeypatch, tmp_path, live, primary, previous=codes, mode=mode,
                    codes=codes if code == "btc" else CODES, primary_codes=CODES if code == "btc" else codes)
    assert rates[code] == kept(row(code))


def guard_store(tmp_path):
    headline_log = importlib.import_module("headline_log")
    return tmp_path / "state" / feed_guard.GUARD_FILE, headline_log.derive(base64.b64decode(KEY), feed_guard.GUARD_INFO)


def read_guard(tmp_path):
    path, key = guard_store(tmp_path)
    return importlib.import_module("headline_log").decrypt_row(key, path.read_text(encoding="ascii"))


def age_hold(tmp_path, code, seconds):
    path, key = guard_store(tmp_path)
    state = read_guard(tmp_path)
    value, since, _ = state[code]["hold"]
    state[code]["hold"] = [value, since - seconds, time.time()]
    path.write_text(importlib.import_module("headline_log").encrypt_row(key, state), encoding="ascii")


def lone(monkeypatch, tmp_path, factor, **kwargs):
    kwargs.setdefault("previous", None)
    kwargs.setdefault("key", KEY)
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / "state"))
    if factor is None:
        return publish(monkeypatch, tmp_path, {}, None, codes=CODES[1:], **kwargs)
    return publish(monkeypatch, tmp_path, {"usd": factor}, None, **kwargs)


def held(state, factor, now, live=None):
    results = [source("hansha", {"usd": factor}, ["usd"])]
    if live is not None:
        results.append(source("bonbast", {"usd": live}, ["usd"]))
    return "usd" in feed_guard.price_conflicts(results, {"usd": row("usd")}, INSTRUMENTS, state, now)


def test_consistent_move_over_3x_is_accepted_after_15_minutes_and_not_before():
    state = {}
    assert all(held(state, 10.0, t) for t in (0, 300, 600, 899))
    assert not held(state, 10.0, 900)
    assert not held(state, 10.0, 960)


def test_small_drift_between_readings_keeps_the_timer():
    state = {}
    assert held(state, 10.0, 0) and held(state, 10.4, 450)
    assert not held(state, 10.8, 900)


def test_inconsistent_reading_restarts_the_timer():
    state = {}
    assert held(state, 10.0, 0) and held(state, 10.6, 300) and held(state, 10.6, 900)
    assert not held(state, 10.6, 1200)


def test_long_gap_restarts_the_timer():
    state = {}
    assert held(state, 10.0, 0) and held(state, 10.0, 601) and held(state, 10.0, 1200)
    assert not held(state, 10.0, 1501)


@pytest.mark.parametrize("factor,live", [(10.0, 20.0), (1.0, None)])
def test_two_sources_or_a_normal_reading_clear_the_timer(factor, live):
    state = {}
    assert held(state, 10.0, 0)
    held(state, factor, 300, live)
    assert "hold" not in state["usd"]
    assert held(state, 10.0, 900)


def test_stored_level_does_not_referee_two_sources():
    results = [source("hansha", {"usd": 10.0}, ["usd"]), source("bonbast", {}, ["usd"])]
    state = {"usd": {"last": base_level("usd")}}
    assert feed_guard.price_conflicts(results, {}, INSTRUMENTS, state, 0)["usd"] == {"hansha", "bonbast"}


def test_missing_code_then_wrong_then_corrected_lone_source(monkeypatch, tmp_path):
    lone(monkeypatch, tmp_path, 1.0, previous=CODES)
    assert "usd" not in lone(monkeypatch, tmp_path, None)
    assert "usd" not in lone(monkeypatch, tmp_path, 10.0)
    assert level(lone(monkeypatch, tmp_path, 1.0), "usd") == base_level("usd")


def test_held_value_survives_reload_and_is_then_published(monkeypatch, tmp_path):
    assert level(lone(monkeypatch, tmp_path, 10.0, previous=CODES), "usd") == base_level("usd")
    age_hold(tmp_path, "usd", 900)
    assert level(lone(monkeypatch, tmp_path, 10.0), "usd") == base_level("usd") * 10
    assert read_guard(tmp_path)["usd"]["last"] == base_level("usd") * 10


@pytest.mark.parametrize("age", [0, 900])
def test_hold_survives_a_refused_publish(monkeypatch, tmp_path, age):
    lone(monkeypatch, tmp_path, 10.0, previous=CODES)
    age_hold(tmp_path, "usd", age)
    before = read_guard(tmp_path)["usd"]["hold"][1]
    lone(monkeypatch, tmp_path, 10.0, min_direct=100, expected=2)
    assert read_guard(tmp_path)["usd"]["hold"][:2] == [base_level("usd") * 10, before]
    assert read_guard(tmp_path)["usd"].get("last") != base_level("usd") * 10


def test_state_is_not_clear_text_on_disk(monkeypatch, tmp_path, capsys):
    lone(monkeypatch, tmp_path, 10.0, previous=CODES)
    path = guard_store(tmp_path)[0]
    raw = path.read_bytes()
    assert not any(t in raw for t in (b'"usd"', b'"hold"', b'"last"', str(base_level("usd")).encode()))
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    assert "usd" not in capsys.readouterr().err


@pytest.mark.parametrize("content", [b"junk", b"\xff\xfe", b""])
def test_corrupt_state_file_is_tolerated(monkeypatch, tmp_path, capsys, content):
    path = guard_store(tmp_path)[0]
    path.parent.mkdir()
    path.write_bytes(content)
    assert level(lone(monkeypatch, tmp_path, 10.0, previous=CODES), "usd") == base_level("usd")
    assert "price guard: state" in capsys.readouterr().err
    assert read_guard(tmp_path)["usd"]["hold"]


def test_no_key_writes_nothing_and_warns(monkeypatch, tmp_path, capsys):
    assert level(lone(monkeypatch, tmp_path, 10.0, previous=CODES, key=None), "usd") == base_level("usd")
    assert not guard_store(tmp_path)[0].exists()
    assert "price guard: state off" in capsys.readouterr().err


def results_of(primary=None, live=None, code="usd"):
    out = []
    if primary is not None:
        out.append(source("hansha", {code: primary}, [code]))
    if live is not None:
        out.append(source("bonbast", {code: live}, [code]))
    return out


def conflicts(state, previous, primary=None, live=None, now=0, accepted=None):
    rows = {"usd": row("usd", previous)}
    return feed_guard.price_conflicts(results_of(primary, live), rows, INSTRUMENTS, state, now, accepted).get("usd")


def test_accepted_lone_value_does_not_referee_the_returning_source():
    state = {}
    assert conflicts(state, 1.0, primary=1.0, live=1.01) is None
    assert conflicts(state, 1.0, primary=10.0, now=100) == {"hansha"}
    assert conflicts(state, 1.0, primary=10.0, now=700) == {"hansha"}
    assert conflicts(state, 1.0, primary=10.0, now=1100) is None
    assert conflicts(state, 10.0, primary=10.0, live=1.0, now=1200) == {"hansha"}
    assert conflicts(state, 10.0, live=1.0, now=1300) is None


@pytest.mark.parametrize("primary,expected", [(1.04, 1.04), (1.06, 1.0)])
def test_confirmed_level_moves_only_when_sources_closely_agree(primary, expected):
    state = {}
    conflicts(state, 1.0, primary=primary, live=primary * (1.0 if expected != 1.0 else 1.06))
    assert state["usd"]["confirmed"] == pytest.approx(base_level("usd") * expected, rel=1e-4)


def test_empty_state_is_seeded_from_the_published_row():
    state = {}
    conflicts(state, 1.0, primary=10.0)
    assert state["usd"]["confirmed"] == base_level("usd")


def test_accepted_hold_is_counted():
    state, accepted = {}, set()
    for now in (0, 500, 900):
        conflicts(state, 1.0, primary=10.0, now=now, accepted=accepted)
    assert accepted == {"usd"}


def test_carried_time_counts_only_consecutive_readings():
    state = {}
    times = [0, 600, 1200, 9000, 9600]
    assert [feed_guard.note_carried(state, ["usd"], t) for t in times] == [0, 0, 0, 0, 0]
    assert feed_guard.note_carried(state, ["usd"], 9700) == 1
    assert feed_guard.note_carried(state, ["usd"], 9800) == 0


def test_warnings_carry_counts_only(monkeypatch, tmp_path, capsys):
    lone(monkeypatch, tmp_path, 10.0, previous=CODES)
    path, key = guard_store(tmp_path)
    state = read_guard(tmp_path)
    state["usd"]["carried"] = [1800, time.time() - 60]
    path.write_text(importlib.import_module("headline_log").encrypt_row(key, state), encoding="ascii")
    lone(monkeypatch, tmp_path, 10.0)
    assert "::warning::price guard: 1 codes carried over 30 minutes" in capsys.readouterr().out
    age_hold(tmp_path, "usd", 900)
    lone(monkeypatch, tmp_path, 10.0)
    assert "::warning::price guard: 1 held values accepted" in capsys.readouterr().out
    assert "carried" not in read_guard(tmp_path)["usd"]


def computed_row(factor=1.0, code="pln"):
    ins = next(i for i in INSTRUMENTS if i["code"] == code)
    return {"code": code, "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"], "buy": round(900 * factor),
            "sell": round(1000 * factor), "price": None, "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"],
            "computed": True, "buyRaw": 900 * factor, "sellRaw": 1000 * factor}


@pytest.mark.parametrize("factor,published", [(10.0, 1.0), (2.0, 2.0)])
def test_computed_row_more_than_3x_from_its_last_value_is_held(monkeypatch, tmp_path, factor, published):
    run_main(monkeypatch, tmp_path, lambda order: [source("bonbast", {}), source("hansha", {})])
    monkeypatch.setattr(feed_sources, "fetch_computed_rates", lambda *a: [computed_row(factor)])
    out = tmp_path / "out" / "v1"
    out.mkdir(parents=True)
    doc = {"fetchedAt": iso(9), "source": "hansha", "rates": [row(c) for c in CODES] + [computed_row()]}
    (out / "latest").write_text(json.dumps(doc), encoding="utf-8")
    assert mod.main() == 0
    rates = {r["code"]: r for r in json.loads((out / "latest").read_text(encoding="utf-8"))["rates"]}
    assert rates["pln"] == (computed_row(published) if published == 2.0 else kept(computed_row(published)))


def ticker_btc(monkeypatch):
    monkeypatch.setattr(feed_sources.usd_ticker, "fetch", lambda session, stats: {"btc": 7.0})


@MODES
def test_ticker_fills_btc_only_when_no_direct_row_exists(monkeypatch, tmp_path, mode):
    ticker_btc(monkeypatch)
    rates = publish(monkeypatch, tmp_path, {}, {}, previous=CODES, mode=mode)
    assert rates["btc"]["price"] == 7.0 and rates["btc"]["usdPrice"] == 7.0
    assert set(rates["btc"]) == set(row("btc")) | {"usdPrice", "icon"}


@MODES
@pytest.mark.parametrize("previous", [CODES + ["btc"], CODES])
def test_ticker_never_overrides_a_held_btc_row(monkeypatch, tmp_path, mode, previous):
    ticker_btc(monkeypatch)
    out = tmp_path / "state"
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(out))
    rates = publish(monkeypatch, tmp_path, {"btc": 10.0}, {}, previous=previous, codes=CODES + ["btc"],
                    primary_codes=CODES, mode=mode, key=KEY)
    if "btc" in previous:
        assert rates["btc"]["price"] == base_level("btc")
    else:
        assert rates["btc"]["price"] == base_level("btc") * 10


def split_run(steps, state=None):
    state = {"usd": {"confirmed": base_level("usd")}} if state is None else state
    return [feed_guard.price_holds(results_of(primary, live), state, now) == {"usd"} for now, primary, live in steps], state


def test_wrong_primary_is_held_until_it_is_corrected():
    held_at, state = split_run([(0, 1.0, 1.0), (60, 1.1, 1.0), (300, 1.1, 1.0), (400, 1.0, 1.0)])
    assert held_at == [False, True, True, False]
    assert "split" not in state["usd"]


def test_wrong_live_value_never_starts_a_hold():
    held_at, state = split_run([(0, 1.0, 1.1), (300, 1.0, 1.1), (600, 1.0, 1.0)])
    assert held_at == [False, False, False]
    assert "split" not in state["usd"]


@pytest.mark.parametrize("primary,live,held_at", [(1.06, 1.0, True), (1.0, 1.06, False)])
def test_one_source_lagging_a_real_move_ends_when_both_reach_it(primary, live, held_at):
    state = {}
    rows = {"usd": row("usd")}
    for now, first, second, expected in [(0, 1.0, 1.0, False), (60, primary, live, held_at), (120, 1.06, 1.06, False)]:
        feed_guard.price_conflicts(results_of(first, second), rows, INSTRUMENTS, state, now)
        assert (feed_guard.price_holds(results_of(first, second), state, now) == {"usd"}) is expected
    assert state["usd"] == {"confirmed": round(base_level("usd") * 1.06)}


def test_hold_ends_after_15_minutes_and_stays_ended():
    steps = [(t, 1.1, 1.0) for t in (0, 450, 899, 900, 1400, 1900, 2400)]
    assert split_run(steps)[0] == [True, True, True, False, False, False, False]


def test_drifting_or_alternating_values_do_not_extend_the_hold():
    drift = [(0, 1.1, 1.0), (300, 1.3, 1.0), (600, 1.6, 1.0), (900, 2.0, 1.0)]
    assert split_run(drift)[0] == [True, True, True, False]
    swapped = [(0, 1.1, 1.0), (450, 1.0, 1.1), (900, 1.1, 1.0)]
    assert split_run(swapped)[0] == [True, False, False]


def test_a_missing_source_does_not_restart_the_hold():
    assert split_run([(0, 1.1, 1.0), (450, None, 1.0), (500, 1.1, None), (600, 1.1, 1.0), (900, 1.1, 1.0)])[0] \
        == [True, False, False, True, False]


def test_a_gap_never_restarts_the_hold():
    steps = [(t, 1.1, 1.0) for t in (0, 899, 900, 11700, 54000)]
    assert split_run(steps)[0] == [True, True, False, False, False]
    interrupted = [(0, 1.1, 1.0), (300, 1.1, None), (11700, 1.1, 1.0), (11760, 1.0, 1.0), (11820, 1.1, 1.0)]
    assert split_run(interrupted)[0] == [True, False, False, False, True]


@pytest.mark.parametrize("clock,expected", [
    ("2026-12-23T08:00", True), ("2026-12-23T16:44", True), ("2026-12-23T16:45", False), ("2026-12-23T16:59", False),
    ("2026-12-23T20:30", False), ("2026-12-24T12:44", True), ("2026-12-24T12:45", False), ("2026-12-25T12:00", False)])
def test_a_hold_is_used_only_when_it_can_end_the_same_day(clock, expected):
    assert feed_guard.hold_can_end(datetime.fromisoformat(f"{clock}:00+03:30").timestamp()) is expected


def test_no_hold_near_closing_time(monkeypatch, tmp_path):
    paired(monkeypatch, tmp_path, {}, {}, "live-first", previous=CODES)
    rates = paired(monkeypatch, tmp_path, {"usd": 1.1}, {}, "live-first", can_end=False)
    assert level(rates, "usd") == round(base_level("usd") * 1.1)


def test_no_confirmed_level_means_no_hold():
    held_at, state = split_run([(0, 1.1, 1.0)], {})
    assert held_at == [False] and state == {}


def paired(monkeypatch, tmp_path, primary, live, mode, can_end=True, **kwargs):
    monkeypatch.setattr(feed_guard, "hold_can_end", lambda now: can_end)
    kwargs.setdefault("previous", None)
    kwargs.setdefault("key", KEY)
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / "state"))
    return publish(monkeypatch, tmp_path, live, primary, mode=mode, **kwargs)


def age_split(tmp_path, code, seconds):
    path, key = guard_store(tmp_path)
    state = read_guard(tmp_path)
    since, _ = state[code]["split"]
    state[code]["split"] = [since - seconds, time.time()]
    path.write_text(importlib.import_module("headline_log").encrypt_row(key, state), encoding="ascii")


@MODES
def test_wrong_primary_is_replaced_then_accepted_then_corrected(monkeypatch, tmp_path, mode):
    base = base_level("usd")
    assert level(paired(monkeypatch, tmp_path, {}, {}, mode, previous=CODES), "usd") == base
    assert level(paired(monkeypatch, tmp_path, {"usd": 1.1}, {}, mode), "usd") == base
    since = read_guard(tmp_path)["usd"]["split"][0]
    assert level(paired(monkeypatch, tmp_path, {"usd": 1.1}, {}, mode), "usd") == base
    assert read_guard(tmp_path)["usd"]["split"][0] == since
    age_split(tmp_path, "usd", 900)
    for _ in range(2):
        assert level(paired(monkeypatch, tmp_path, {"usd": 1.1}, {}, mode), "usd") == round(base * 1.1)
    assert level(paired(monkeypatch, tmp_path, {}, {}, mode), "usd") == base
    assert "split" not in read_guard(tmp_path)["usd"]


@MODES
def test_wrong_live_value_is_never_published(monkeypatch, tmp_path, mode):
    for previous in (CODES, None, None):
        rates = paired(monkeypatch, tmp_path, {}, {"usd": 1.1}, mode, previous=previous)
        assert level(rates, "usd") == base_level("usd")


@MODES
@pytest.mark.parametrize("primary,live", [({"usd": 1.06}, {}), ({}, {"usd": 1.06})])
def test_lagging_source_publishes_the_old_level_until_both_move(monkeypatch, tmp_path, mode, primary, live):
    moved = {"usd": 1.06}
    assert level(paired(monkeypatch, tmp_path, primary, live, mode, previous=CODES), "usd") == base_level("usd")
    assert level(paired(monkeypatch, tmp_path, moved, moved, mode), "usd") == round(base_level("usd") * 1.06)


@MODES
def test_five_far_codes_get_no_hold(monkeypatch, tmp_path, mode):
    wrong = dict.fromkeys(CODES[:5], 1.1)
    rates = paired(monkeypatch, tmp_path, wrong, {}, mode, previous=CODES)
    assert [level(rates, c) for c in CODES[:5]] == [round(base_level(c) * 1.1) for c in CODES[:5]]
    if mode == "live-first":
        assert feed_sources._LIVE_RUN["kind"] == "diverge"


@MODES
def test_four_far_codes_are_held(monkeypatch, tmp_path, mode):
    rates = paired(monkeypatch, tmp_path, dict.fromkeys(CODES[:4], 1.1), {}, mode, previous=CODES)
    assert [level(rates, c) for c in CODES] == [base_level(c) for c in CODES]


def test_frozen_live_source_gives_the_primary_value_not_a_kept_row(monkeypatch, tmp_path):
    monkeypatch.setattr(mod.live_guard, "frozen_check", lambda state, *a: (True, state))
    rates = paired(monkeypatch, tmp_path, {"usd": 1.1}, {}, "live-first", previous=CODES)
    assert level(rates, "usd") == round(base_level("usd") * 1.1)


@MODES
@pytest.mark.parametrize("broken", ["key", "disk"])
def test_no_hold_when_the_timer_cannot_be_saved(monkeypatch, tmp_path, mode, broken):
    if broken == "disk":
        (tmp_path / "state" / (feed_guard.GUARD_FILE + ".tmp")).mkdir(parents=True)
    rates = paired(monkeypatch, tmp_path, {"usd": 1.1}, {}, mode, previous=CODES, key=None if broken == "key" else KEY)
    assert level(rates, "usd") == round(base_level("usd") * 1.1)


@MODES
def test_equal_inputs_are_logged_as_counts_only(monkeypatch, tmp_path, capsys, mode):
    codes = CODES + ["gram"]
    publish(monkeypatch, tmp_path, {"usd": 1.01, "gbp": 1.1}, {}, previous=codes, mode=mode, codes=codes)
    assert f"inputs: {len(CODES) - 2} of {len(CODES)} shared currencies equal\n" in capsys.readouterr().err


@MODES
def test_disputed_optional_coin_is_left_out_then_returns(monkeypatch, tmp_path, mode):
    points = tmp_path / "out" / "v1" / "intraday" / "sol"
    for second, previous, expected in ((100.0, CODES, 100.0), (110.0, None, None), (100.0, None, 100.0)):
        prices = feed_sources.usd_ticker.merge({}, {"sol": second}, {"sol": 100.0})
        monkeypatch.setattr(feed_sources.usd_ticker, "fetch", lambda session, stats, prices=prices: prices)
        rates = publish(monkeypatch, tmp_path, {}, {}, previous=previous, mode=mode)
        assert rates.get("sol", {}).get("price") == expected
        assert set(CODES) <= set(rates)
        assert all(p["price"] == 100.0 for p in json.loads(points.read_text(encoding="utf-8"))["points"])


def test_a_backup_build_never_shrinks_a_document(monkeypatch, tmp_path):
    import backup_publish
    import publish_loop
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / "elsewhere"))
    environ = backup_publish.make_loop(publish_loop.Env()).environ
    monkeypatch.delenv("GHEYMAT_STATE_DIR")
    assert "GHEYMAT_STATE_DIR" not in environ
    monkeypatch.setenv("GHEYMAT_LIVE_STATE", environ["GHEYMAT_LIVE_STATE"])
    out = tmp_path / "out" / "v1"
    codes = [*CODES, "emami", "gram"]
    for folder, key in (("history", "date"), ("longhistory", "date"), ("intraday", "ts")):
        (out / folder).mkdir(parents=True)
        for code in codes:
            points = [{key: iso(minutes), "price": 5.0, "buy": 4, "sell": 5, "backfill": True} for minutes in (90, 60, 30)]
            (out / folder / code).write_text(json.dumps({"code": code, "days": 3, "points": points}))
    (out / "daily.json").write_text(json.dumps({"start": "2012-10-09", "codes": {"usd": {"2026-11-01": [4, 5]}}}))
    before = {p: json.loads(p.read_text()) for p in out.rglob("*") if p.is_file()}
    publish(monkeypatch, tmp_path, {}, {}, codes=codes, previous=codes)
    for path, doc in before.items():
        now = json.loads(path.read_text())
        assert len(now.get("points", [])) >= len(doc.get("points", [])), path.name
        assert path.name != "daily.json" or now == doc
