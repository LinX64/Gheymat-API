import base64
import math

import pytest

from test_live_first import INSTRUMENTS, clean_env, mod

NOW = 1_000_000.0
KEY = base64.b64encode(b"k" * 32).decode("ascii")
LIVE, PRIMARY = mod.LIVE_NAME, mod.PRIMARY_NAME
TOMAN = {"code": "usd", "quote": "toman", "bonbast_key": "usd1"}


def results(live=None, primary=None, code="usd"):
    return [{"source": name, "rates": [{"code": code, "sell": value}]}
            for name, value in ((LIVE, live), (PRIMARY, primary)) if value is not None]


def conflicts(state, live=None, primary=None, previous=None, now=NOW, instrument=TOMAN, accepted=None):
    return mod.price_conflicts(results(live, primary), previous or {}, [instrument], state, now, accepted)


def pair(sells, buy=1):
    return {"rates": [{"code": f"c{i}", "buy": buy, "sell": s} for i, s in enumerate(sells)]}


@pytest.mark.parametrize("value,expected", [(0, None), (0.5, 0.5), (True, None), ("5", None), (None, None)])
def test_only_positive_numbers_are_sell_prices(value, expected):
    assert mod._sell_of({"sell": value}) == expected


@pytest.mark.parametrize("value,expected", [(0.5, 0.5), (-1, None), (math.inf, None), ("5", None)])
def test_level_accepts_only_positive_finite_numbers(value, expected):
    assert mod._level({"sell": value}) == expected


def test_three_times_apart_is_still_not_wild():
    assert not mod._wild(100, 300)
    assert mod._wild(100, 301)


def test_carried_codes_cross_the_limit_after_exactly_half_an_hour():
    assert mod.note_carried({"a": {"carried": [1799, NOW - 1]}}, ["a"], NOW) == 0
    assert mod.note_carried({"a": {"carried": [1800, NOW - 1]}}, ["a"], NOW) == 1


@pytest.mark.parametrize("change", [{"bonbast_key": None}, {"quote": "usd"}, {"computed": True}])
def test_only_direct_toman_codes_are_seeded_as_confirmed(change):
    state = {}
    conflicts(state, previous={"usd": {"sell": 100}}, instrument=dict(TOMAN, **change))
    assert state == {}
    conflicts(state, previous={"usd": {"sell": 100}})
    assert state == {"usd": {"confirmed": 100.0}}


def test_five_percent_between_sources_still_confirms_the_primary():
    state = {}
    conflicts(state, live=105, primary=100)
    assert state["usd"]["confirmed"] == 100.0
    state = {}
    conflicts(state, live=106, primary=100)
    assert state == {}


def test_a_lone_value_five_percent_from_its_hold_keeps_the_hold():
    state = {"usd": {"confirmed": 10.0, "last": 10.0, "hold": [1000.0, NOW - 60, NOW - 30]}}
    conflicts(state, live=1050)
    assert state["usd"]["hold"] == [1050.0, NOW - 60, NOW]


def test_the_source_nearer_the_reference_by_ratio_is_kept():
    drops = conflicts({}, live=40, primary=150, previous={"usd": {"sell": 100}})
    assert drops == {"usd": {LIVE}}


def test_guard_state_is_saved_in_a_new_folder_and_again_in_an_existing_one(tmp_path, monkeypatch):
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / "a" / "b"))
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", KEY)
    store, state = mod.load_guard_state()
    assert state == {}
    mod.save_guard_state(store, {"usd": {"last": 1.0}})
    assert mod.load_guard_state()[1] == {"usd": {"last": 1.0}}
    mod.save_guard_state(store, {"usd": {"last": 2.0}})
    assert mod.load_guard_state()[1] == {"usd": {"last": 2.0}}


def test_a_zero_price_has_no_level():
    assert mod._level({"buy": 0}) is None


def snap(name, values, **extra):
    return dict({"source": name, "rates": [{"code": c, "buy": 1, "sell": v} for c, v in values.items()]}, **extra)


def test_four_codes_apart_keep_the_live_rows_and_five_reject_them():
    base = {f"c{i}": 100 for i in range(8)}
    far = {f"c{i}": 103 if i < 4 else 100 for i in range(8)}
    kept, replaced = mod.check_divergence(snap(LIVE, far), snap(PRIMARY, base))
    assert kept is not None and replaced == 0
    five = dict(far, c4=103)
    assert mod.check_divergence(snap(LIVE, five), snap(PRIMARY, base)) == (None, 0)


def test_a_row_is_replaced_only_above_five_percent():
    base = {"a": 100, "b": 100}
    live = snap(LIVE, {"a": 105, "b": 106}, observed={"a": "x", "b": "y"})
    kept, replaced = mod.check_divergence(live, snap(PRIMARY, base))
    assert replaced == 1
    assert [r["code"] for r in kept["rates"]] == ["a"]
    assert kept["observed"] == {"a": "x"}


def test_rows_the_primary_cannot_compare_are_ignored():
    live = snap(LIVE, {"a": 100, "only": 9})
    assert mod.check_divergence(live, snap(PRIMARY, {"a": 100})) == (live, 0)


def test_codes_exactly_three_percent_apart_are_counted():
    live = snap(LIVE, {"a": 103, "b": 103, "c": 102})
    assert mod.count_apart(live, snap(PRIMARY, {"a": 100, "b": 100, "c": 100})) == 2


@pytest.fixture
def quiet_guard(monkeypatch):
    monkeypatch.setattr(mod, "_note_block", lambda *a: None)
    monkeypatch.setattr(mod, "_LIVE_RUN", {"outcome": None, "kind": None})
    monkeypatch.setattr(mod, "_LIVE_STATE", mod.live_guard.new_state())


def guarded(live_values, primary_values):
    both = [snap(LIVE, live_values), snap(PRIMARY, primary_values)]
    return mod.apply_live_first_guards(both, NOW, [])


def test_nothing_is_reported_replaced_without_both_sources(quiet_guard):
    assert mod.apply_live_first_guards([snap(LIVE, {"a": 1})], NOW, [])[1] == 0


def test_a_rejected_live_source_reports_no_replacements(quiet_guard):
    base = {f"c{i}": 100 for i in range(6)}
    out, replaced = guarded({c: 110 for c in base}, base)
    assert [s["source"] for s in out] == [PRIMARY] and replaced == 0


def test_a_frozen_live_source_reports_no_replacements(quiet_guard, monkeypatch):
    monkeypatch.setattr(mod.live_guard, "frozen_check", lambda state, *a: (True, state))
    out, replaced = guarded({"a": 100}, {"a": 100})
    assert [s["source"] for s in out] == [PRIMARY] and replaced == 0


@pytest.mark.parametrize("live,line", [({"a": 110, "b": 100}, "live: 1 row replaced\n"),
                                       ({"a": 110, "b": 110}, "live: 2 rows replaced\n")])
def test_replaced_rows_are_reported_in_plain_english(quiet_guard, capsys, live, line):
    guarded(live, {"a": 100, "b": 100})
    assert capsys.readouterr().err == line


def test_fingerprint_is_twelve_characters_and_ignores_row_order():
    rates = [{"code": "a", "sell": 1}, {"code": "b", "sell": 2}]
    assert mod.rates_fingerprint(rates) == mod.rates_fingerprint(rates[::-1])
    assert len(mod.rates_fingerprint(rates)) == 12


def held(state, live, primary):
    both = [snap(name, {"usd": value}) for name, value in ((LIVE, live), (PRIMARY, primary)) if value is not None]
    return mod.price_holds(both, state, NOW)


def test_no_hold_without_both_sources():
    assert held({}, 100, None) == set()


def test_five_percent_apart_ends_a_split():
    state = {"usd": {"confirmed": 100.0, "split": [NOW - 10, NOW - 5]}}
    assert held(state, 105, 100) == set()
    assert state == {"usd": {"confirmed": 100.0}}


def test_sources_equally_far_from_the_reference_start_no_split():
    state = {"usd": {"confirmed": 12.0}}
    assert held(state, 18, 8) == set()
    assert state == {"usd": {"confirmed": 12.0}}


def test_only_codes_usable_on_both_sides_are_shared():
    live = snap(LIVE, {"a": 1, "b": None, "c": 1})
    primary = snap(PRIMARY, {"a": 1, "b": 1})
    assert list(mod.shared_sells(live, primary)) == ["a"]


def test_an_unsaved_guard_state_says_so(tmp_path):
    assert mod.save_guard_state(None, {}) is False
    (tmp_path / "file").write_text("", encoding="utf-8")
    assert mod.save_guard_state((tmp_path / "file" / "state", (bytes(32),)), {}) is False
