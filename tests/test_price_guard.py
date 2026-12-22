import importlib
import json
import time

import pytest

from test_live_first import INSTRUMENTS, NOW, clean_env, iso, mod, run_main

CODES = ["usd", "eur", "gbp", "chf", "cad", "aud", "jpy"]


@pytest.fixture(autouse=True)
def no_ticker(monkeypatch):
    monkeypatch.setattr(mod.usd_ticker, "fetch", lambda session, stats: {})
    monkeypatch.setattr(mod, "SEALER", None)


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


def source(name, factors, codes=CODES):
    return {"source": name, "rates": [row(c, factors.get(c, 1.0)) for c in codes],
            "fetchedAt": iso(1), "sourceModified": iso(1)}


def publish(monkeypatch, tmp_path, live, primary, previous=CODES, mode="live-first", codes=CODES,
            min_direct=1, args=(), expected=0, primary_codes=None, calls=None):
    monkeypatch.setenv("GHEYMAT_ORDER", mode)
    by = {"bonbast": source("bonbast", live, codes)}
    if primary is not None:
        by["hansha"] = source("hansha", primary, codes if primary_codes is None else primary_codes)
    ran = run_main(monkeypatch, tmp_path, lambda order: [by[n] for n in order if n in by], args, min_direct)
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
    wild = {c: 0.1 for c in CODES[:6]}
    rates = publish(monkeypatch, tmp_path, {"jpy": 1.01}, wild, mode=mode)
    assert [level(rates, c) for c in CODES[:6]] == [base_level(c) for c in CODES[:6]]
    if mode == "live-first":
        assert level(rates, "jpy") == round(base_level("jpy") * 1.01)
        assert mod._LIVE_RUN["kind"] is None


@MODES
def test_neither_near_the_last_value_keeps_the_previous_row(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {"usd": 100.0}, {"usd": 10.0}, mode=mode)
    assert rates["usd"] == row("usd")
    assert list(rates) == [i["code"] for i in INSTRUMENTS if i["code"] in CODES]


@MODES
@pytest.mark.parametrize("previous", [None, CODES[1:]])
def test_no_previous_value_omits_the_code(monkeypatch, tmp_path, mode, previous):
    rates = publish(monkeypatch, tmp_path, {}, {"usd": 0.1}, previous=previous, mode=mode)
    assert "usd" not in rates and level(rates, "eur") == base_level("eur")


@pytest.mark.parametrize("primary", [{}, {c: 10.0 for c in CODES[:5]}])
def test_live_wrong_on_many_codes_is_blocked_as_a_whole(monkeypatch, tmp_path, primary):
    live = {c: 100.0 for c in CODES[:5]} | {"gram": 0.1}
    rates = publish(monkeypatch, tmp_path, live, primary, codes=CODES + ["gram"], primary_codes=CODES)
    assert mod._LIVE_RUN["kind"] == "diverge"
    assert "gram" not in rates
    assert [level(rates, c) for c in CODES] == [base_level(c) for c in CODES]


@pytest.mark.parametrize("previous", [None, CODES[5:]])
def test_unproven_live_rows_without_a_previous_value_block_the_source(monkeypatch, tmp_path, previous):
    rates = publish(monkeypatch, tmp_path, {c: 0.1 for c in CODES[:5]} | {"jpy": 1.01}, {}, previous=previous)
    assert mod._LIVE_RUN["kind"] == "diverge"
    assert not set(CODES[:5]) & set(rates)
    assert level(rates, "jpy") == base_level("jpy")


def test_dropped_live_source_does_not_let_the_wild_primary_row_through(monkeypatch, tmp_path):
    moved = {c: 1.04 for c in CODES[1:6]}
    rates = publish(monkeypatch, tmp_path, moved, {"usd": 0.1})
    assert mod._LIVE_RUN["kind"] == "diverge"
    assert rates["usd"] == row("usd")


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
    monkeypatch.setattr(mod, "fetch_computed_rates", lambda s, rates, i: pivots.append(level({"eur": rates[0]}, "eur")) or [])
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
    results, replaced = mod.apply_live_first_guards([live, primary], NOW, None, {"usd"})
    assert replaced == 0 and results[0] is live
    assert seen == [(mod.rates_fingerprint(live["rates"]), mod.core_fingerprint(primary, INSTRUMENTS))]


@MODES
def test_kept_rows_count_toward_the_publish_floor(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {"usd": 100.0}, {"usd": 10.0}, mode=mode, min_direct=len(CODES))
    assert rates["usd"] == row("usd")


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
    live = {c: 10.0 for c in CODES}
    rates = publish(monkeypatch, tmp_path, live, None, mode=mode)
    assert [level(rates, c) for c in CODES] == [base_level(c) for c in CODES]
    assert json.loads((tmp_path / "out" / "v1" / "latest").read_text(encoding="utf-8"))["source"] == "hansha"
    assert not any((tmp_path / "out" / "v1" / "intraday" / c).exists() for c in CODES)
    rates = publish(monkeypatch, tmp_path, live, {}, previous=None, mode=mode)
    assert [level(rates, c) for c in CODES] == [base_level(c) for c in CODES]


def test_primary_wild_for_two_iterations_after_a_divergence_block_keeps_the_last_row(monkeypatch, tmp_path):
    monkeypatch.setenv("GHEYMAT_LIVE_STATE", str(tmp_path / "live-state.json"))
    calls = []
    publish(monkeypatch, tmp_path, {c: 100.0 for c in CODES[:5]}, {}, calls=calls)
    assert mod._LIVE_RUN["kind"] == "diverge"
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
def test_live_only_code_moving_more_than_3x_still_publishes(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {"btc": 10.0}, {}, previous=CODES + ["btc"],
                    codes=CODES + ["btc"], primary_codes=CODES, mode=mode)
    assert level(rates, "btc") == round(base_level("btc") * 10)


@MODES
def test_primary_only_code_moving_more_than_3x_still_publishes(monkeypatch, tmp_path, mode):
    rates = publish(monkeypatch, tmp_path, {}, {"eth": 10.0}, previous=CODES + ["eth"],
                    codes=CODES, primary_codes=CODES + ["eth"], mode=mode)
    assert level(rates, "eth") == round(base_level("eth") * 10)
