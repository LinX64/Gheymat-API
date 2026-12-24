import base64
import math

import pytest

import feed_guard
import feed_sources
from test_live_first import clean_env, mod

NOW = 1_000_000.0
KEY = base64.b64encode(b"k" * 32).decode("ascii")
LIVE, PRIMARY = mod.LIVE_NAME, mod.PRIMARY_NAME
TOMAN = {"code": "usd", "quote": "toman", "bonbast_key": "usd1"}


def results(live=None, primary=None, code="usd"):
    return [{"source": name, "rates": [{"code": code, "sell": value}]}
            for name, value in ((LIVE, live), (PRIMARY, primary)) if value is not None]


def conflicts(state, live=None, primary=None, previous=None, now=NOW, instrument=TOMAN, accepted=None):
    return feed_guard.price_conflicts(results(live, primary), previous or {}, [instrument], state, now, accepted)


@pytest.mark.parametrize("value,expected", [(0, None), (0.5, 0.5), (True, None), ("5", None), (None, None)])
def test_only_positive_numbers_are_sell_prices(value, expected):
    assert feed_sources._sell_of({"sell": value}) == expected


@pytest.mark.parametrize("value,expected", [(0.5, 0.5), (-1, None), (math.inf, None), ("5", None)])
def test_level_accepts_only_positive_finite_numbers(value, expected):
    assert feed_sources._level({"sell": value}) == expected


def test_the_registered_limits_do_not_drift():
    assert (feed_guard.DIVERGE_CODES, feed_guard.DIVERGE_PCT, feed_guard.REPLACE_PCT) == (5, 0.03, 0.05)
    assert (feed_guard.WILD_FACTOR, feed_guard.HOLD_SECONDS) == (3, 900)
    assert (feed_guard.HOLD_GAP_SECONDS, feed_guard.STALE_CARRY_SECONDS) == (600, 1800)


def test_three_times_apart_is_still_not_wild():
    assert not feed_guard._wild(100, 300)
    assert feed_guard._wild(100, 301)


def test_carried_codes_cross_the_limit_after_exactly_half_an_hour():
    assert feed_guard.note_carried({"a": {"carried": [1799, NOW - 1]}}, ["a"], NOW) == 0
    assert feed_guard.note_carried({"a": {"carried": [1800, NOW - 1]}}, ["a"], NOW) == 1


def test_a_long_gap_does_not_count_as_carried_time():
    state = {"gap": {"carried": [5, NOW - 601]}, "steady": {"carried": [5, NOW - 600]}}
    feed_guard.note_carried(state, ["gap", "steady", "new"], NOW)
    assert {c: e["carried"] for c, e in state.items()} == {"gap": [5, NOW], "steady": [605, NOW], "new": [0, NOW]}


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


@pytest.mark.parametrize("value,since,seen,passes,hold", [
    (1000, NOW - 899, NOW - 600, False, [1000.0, NOW - 899, NOW]),
    (1000, NOW - 900, NOW - 600, True, [1000.0, NOW - 900, NOW]),
    (1000, NOW - 900, NOW - 601, False, [1000.0, NOW, NOW]),
    (1051, NOW - 900, NOW - 600, False, [1051.0, NOW, NOW]),
])
def test_a_lone_value_is_accepted_after_a_steady_quarter_of_an_hour(value, since, seen, passes, hold):
    for accepted in (set(), None):
        state = {"usd": {"confirmed": 10.0, "last": 10.0, "hold": [1000.0, since, seen]}}
        assert conflicts(state, live=value, accepted=accepted) == ({} if passes else {"usd": {LIVE}})
        assert state["usd"]["hold"] == hold
        assert accepted is None or accepted == ({"usd"} if passes else set())


def test_a_code_without_a_usable_price_has_no_conflict():
    assert conflicts({}) == {}
    assert conflicts({}, live=0, primary=100) == {}


def test_the_source_nearer_the_reference_by_ratio_is_kept():
    drops = conflicts({}, live=40, primary=150, previous={"usd": {"sell": 100}})
    assert drops == {"usd": {LIVE}}


def test_guard_state_is_saved_in_a_new_folder_and_again_in_an_existing_one(tmp_path, monkeypatch):
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / "a" / "b"))
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", KEY)
    store, state = feed_guard.load_guard_state()
    assert state == {}
    assert feed_guard.save_guard_state(store, {"usd": {"last": 1.0}}) is True
    assert feed_guard.load_guard_state()[1] == {"usd": {"last": 1.0}}
    feed_guard.save_guard_state(store, {"usd": {"last": 2.0}})
    assert feed_guard.load_guard_state()[1] == {"usd": {"last": 2.0}}


def test_no_folder_or_no_key_means_no_stored_state(tmp_path, monkeypatch):
    for name in ("GHEYMAT_STATE_DIR", "GHEYMAT_STATE_KEY", "GHEYMAT_PAYLOAD_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert feed_guard.load_guard_state() == (None, {})
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path))
    assert feed_guard.load_guard_state() == (None, {})


def test_a_zero_price_has_no_level():
    assert feed_sources._level({"buy": 0}) is None


def snap(name, values, **extra):
    return dict({"source": name, "rates": [{"code": c, "buy": 1, "sell": v} for c, v in values.items()]}, **extra)


def test_four_codes_apart_keep_the_live_rows_and_five_reject_them():
    base = {f"c{i}": 100 for i in range(8)}
    far = {f"c{i}": 103 if i < 4 else 100 for i in range(8)}
    kept, replaced = feed_guard.check_divergence(snap(LIVE, far), snap(PRIMARY, base))
    assert kept is not None and replaced == 0
    five = dict(far, c4=103)
    assert feed_guard.check_divergence(snap(LIVE, five), snap(PRIMARY, base)) == (None, 0)


def test_a_row_is_replaced_only_above_five_percent():
    base = {"a": 100, "b": 100}
    live = snap(LIVE, {"a": 105, "b": 106}, observed={"a": "x", "b": "y"})
    kept, replaced = feed_guard.check_divergence(live, snap(PRIMARY, base))
    assert replaced == 1
    assert [r["code"] for r in kept["rates"]] == ["a"]
    assert kept["observed"] == {"a": "x"}


def test_rows_the_primary_cannot_compare_are_ignored():
    live = snap(LIVE, {"a": 100, "only": 9})
    assert feed_guard.check_divergence(live, snap(PRIMARY, {"a": 100})) == (live, 0)


def test_codes_exactly_three_percent_apart_are_counted():
    live = snap(LIVE, {"a": 103, "b": 103, "c": 102})
    assert feed_guard.count_apart(live, snap(PRIMARY, {"a": 100, "b": 100, "c": 100})) == 2


@pytest.fixture
def quiet_guard(monkeypatch):
    monkeypatch.setattr(feed_guard, "_note_block", lambda *a: None)
    monkeypatch.setattr(feed_sources, "_LIVE_RUN", {"outcome": None, "kind": None})
    monkeypatch.setattr(feed_sources, "_LIVE_STATE", mod.live_guard.new_state())


def guarded(live_values, primary_values):
    both = [snap(LIVE, live_values), snap(PRIMARY, primary_values)]
    return feed_guard.apply_live_first_guards(both, NOW, [])


def test_nothing_is_reported_replaced_without_both_sources(quiet_guard):
    assert feed_guard.apply_live_first_guards([snap(LIVE, {"a": 1})], NOW, [])[1] == 0


def test_a_rejected_live_source_reports_no_replacements(quiet_guard):
    base = {f"c{i}": 100 for i in range(6)}
    out, replaced = guarded(dict.fromkeys(base, 110), base)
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


def test_only_the_live_side_loses_its_replaced_rows(quiet_guard):
    out, replaced = guarded({"a": 110, "b": 100}, {"a": 100, "b": 100})
    assert [(s["source"], [r["code"] for r in s["rates"]]) for s in out] == [(LIVE, ["b"]), (PRIMARY, ["a", "b"])]
    assert replaced == 1


def test_instruments_are_loaded_only_when_none_are_given(quiet_guard, monkeypatch):
    loaded = []
    monkeypatch.setattr(feed_guard, "load_instruments", lambda: loaded.append(1) or [])
    both = [snap(LIVE, {"a": 100}), snap(PRIMARY, {"a": 100})]
    feed_guard.apply_live_first_guards(both, NOW, [])
    assert not loaded
    feed_guard.apply_live_first_guards(both, NOW)
    assert loaded


def test_the_core_fingerprint_reads_core_codes_only():
    primary = snap(PRIMARY, {"a": 1, "b": 2})
    core = feed_guard.core_fingerprint(primary, [coin("a"), coin("b", computed=True)])
    assert core == feed_guard.rates_fingerprint(primary["rates"][:1])


def test_fingerprint_is_twelve_characters_and_ignores_row_order():
    rates = [{"code": "a", "sell": 1}, {"code": "b", "sell": 2}]
    assert mod.rates_fingerprint(rates) == mod.rates_fingerprint(rates[::-1])
    assert len(mod.rates_fingerprint(rates)) == 12


def held(state, live, primary):
    both = [snap(name, {"usd": value}) for name, value in ((LIVE, live), (PRIMARY, primary)) if value is not None]
    return feed_guard.price_holds(both, state, NOW)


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


@pytest.mark.parametrize("live,primary,split,kept,waiting", [
    (110, 90, None, [NOW, NOW], {"usd"}),
    (110, 90, [NOW - 899, NOW - 5], [NOW - 899, NOW], {"usd"}),
    (110, 90, [NOW - 900, NOW - 5], [NOW - 900, NOW], set()),
    (120, 101, [NOW - 10, NOW - 5], [NOW - 10, NOW], set()),
])
def test_a_live_price_nearer_the_reference_waits_a_quarter_of_an_hour(live, primary, split, kept, waiting):
    state = {"usd": {"confirmed": 100.0, **({"split": split} if split else {})}}
    assert held(state, live, primary) == waiting
    assert state["usd"]["split"] == kept


@pytest.mark.parametrize("opened,ends", [((), False), ((0,), False), ((900,), False), ((0, -900), False), ((0, 900), True)])
def test_a_hold_needs_an_open_window_from_start_to_end(monkeypatch, opened, ends):
    monkeypatch.setattr(feed_guard.cadence, "in_day_window", lambda at: at - NOW in opened)
    assert feed_guard.hold_can_end(NOW) is ends


def test_only_codes_usable_on_both_sides_are_shared():
    live = snap(LIVE, {"a": 1, "b": None, "c": 1})
    primary = snap(PRIMARY, {"a": 1, "b": 1})
    assert list(feed_guard.shared_sells(live, primary)) == ["a"]


def test_an_unsaved_guard_state_says_so(tmp_path):
    assert feed_guard.save_guard_state(None, {}) is False
    (tmp_path / "file").write_text("", encoding="utf-8")
    assert feed_guard.save_guard_state((tmp_path / "file" / "state", (bytes(32),)), {}) is False


def coin(code, computed=False):
    return {"code": code, "kind": "currency", "unit": 1, "quote": "toman", "bonbast_key": code, "computed": computed,
            "en": code, "fa": code, "flag": "x"}


def priced(code, sell=100):
    return {"code": code, "kind": "currency", "quote": "toman", "buy": sell, "sell": sell, "price": None}


@pytest.mark.parametrize("can_end,saved,skipped", [(True, True, {"a", "h"}), (False, True, {"a"}), (True, False, {"a"})])
def test_a_held_live_row_is_excused_only_when_the_hold_can_end_and_is_saved(monkeypatch, can_end, saved, skipped):
    seen = []
    monkeypatch.setattr(feed_guard, "price_conflicts", lambda *args: {"a": {PRIMARY}, "b": {LIVE}})
    monkeypatch.setattr(feed_guard, "price_holds", lambda *args: {"h"})
    monkeypatch.setattr(feed_guard, "hold_can_end", lambda now: can_end)
    monkeypatch.setattr(feed_guard, "save_guard_state", lambda *args: saved)
    monkeypatch.setattr(feed_guard, "apply_live_first_guards", lambda rows, now, instruments, skip: (seen.append(skip) or rows, 0))
    rows = results(live=100)
    assert mod.guard_results(rows, {}, [TOMAN], (None, {}), NOW, True, set()) == (
        rows, {"a": {PRIMARY}, "b": {LIVE}}, skipped - {"a"})
    assert seen == [skipped]


@pytest.mark.parametrize("checked,kept", [(None, set()), ({"rates": []}, {"h"})])
def test_a_live_source_too_far_apart_holds_nothing(monkeypatch, checked, kept):
    monkeypatch.setattr(feed_guard, "price_holds", lambda *args: {"h"})
    monkeypatch.setattr(feed_guard, "hold_can_end", lambda now: True)
    monkeypatch.setattr(feed_guard, "save_guard_state", lambda *args: True)
    monkeypatch.setattr(feed_guard, "check_divergence", lambda *args: (checked, 0))
    rows = [{"source": name, "rates": [priced("a")]} for name in (LIVE, PRIMARY)]
    assert feed_guard.guard_results(rows, {}, [], (None, {}), NOW, False, set())[2] == kept


def test_the_equal_line_counts_currencies_with_the_same_prices():
    gold = dict(priced("gold"), kind="gold")
    live = {"rates": [priced("a"), priced("b"), priced("c", 101), gold]}
    primary = {"rates": [priced("a"), priced("b"), priced("c"), gold]}
    assert feed_guard.equal_line(live, primary) == "inputs: 2 of 3 shared currencies equal"


def test_the_gap_line_names_the_real_limit(capsys):
    rows = [dict(s, rates=[priced("a", value)]) for s, value in zip(results(live=1, primary=1), (100, 110))]
    mod.guard_results(rows, {}, [coin("a")], (None, {}), NOW, False, set())
    assert "live: 1 codes 3% apart" in capsys.readouterr().err


def test_only_the_conflicting_source_loses_its_row():
    rows = [{"source": LIVE, "rates": [priced("a"), priced("b")]}, {"source": PRIMARY, "rates": [priced("a")]}]
    assert mod.drop_conflicts(rows, {}) is rows
    assert mod.drop_conflicts(rows, {"a": {LIVE}}) == [{"source": LIVE, "rates": [priced("b")]}, rows[1]]


def test_a_dropped_code_keeps_its_last_row_when_nothing_else_has_it():
    last = {"a": priced("a", 90), "b": priced("b", 90), "empty": priced("empty", None)}
    conflicted = dict.fromkeys(("a", "b", "empty", "new"), {LIVE})
    snapshot = {"source": "one", "rates": [priced("b")]}
    assert mod.carry_over(snapshot, {"source": "old"}, last, conflicted, [coin("a"), coin("b")]) == [last["a"]]
    assert snapshot == {"source": "one", "rates": [last["a"], priced("b")]}
    nothing = {"source": "none", "rates": []}
    assert mod.carry_over(nothing, {"source": "old"}, last, {"a": {LIVE}}, [coin("a")]) == [last["a"]]
    assert nothing["source"] == "old"
    assert mod.carry_over({"source": "none", "rates": []}, None, {}, {}, []) == []


@pytest.mark.parametrize("live_row,conflicted,quiet,asked,used", [
    ("live", {}, False, 1, "live"), (None, {}, False, 1, "eur"), ("live", {"eur": {LIVE}}, False, 0, "eur"),
    ("live", {}, True, 0, None),
])
def test_cross_rates_use_the_live_euro_then_the_published_one(monkeypatch, live_row, conflicted, quiet, asked, used):
    calls, pivots = [], []
    monkeypatch.setattr(feed_sources, "cross_rate_pivot", lambda *args: calls.append(1) or (live_row and {"code": live_row}))
    monkeypatch.setattr(feed_sources, "fetch_computed_rates", lambda session, rows, instruments: pivots.extend(rows) or ["row"])
    snapshot = {"rates": [{"code": "usd"}, {"code": "eur"}]}
    got = mod.compute_rates(None, [], snapshot, conflicted, [], quiet)
    assert (len(calls), [p["code"] for p in pivots]) == (asked, [used] if used else [])
    assert got == (["row"] if used else [])


def test_a_cross_rate_error_leaves_no_computed_rows(monkeypatch):
    monkeypatch.setattr(feed_sources, "cross_rate_pivot", lambda *args: 1 / 0)
    assert mod.compute_rates(None, [], {"rates": []}, {}, [], False) == []


def test_a_wild_computed_row_is_swapped_for_its_last_value(capsys):
    codes = [coin(c, computed=True) for c in ("fine", "wild", "fresh")]
    last = {"wild": priced("wild", 100), "fine": priced("fine", 100)}
    state = {"kept": {"carried": [feed_guard.STALE_CARRY_SECONDS, NOW - 1]}, "fresh": {"last": 100}}
    computed = [priced("fine", 101), priced("wild", 1000), priced("fresh", 1000)]
    carried = [priced("kept")]
    got = mod.guard_computed(computed, [priced("passed", 5), priced("blank", None)], carried, last, codes,
                             (None, state), NOW, set())
    assert got == [priced("fine", 101), last["wild"]]
    assert carried == [priced("kept"), last["wild"]]
    assert (state["passed"]["last"], state["fine"]["last"]) == (5, 101) and "blank" not in state
    assert "1 codes carried over 30 minutes" in capsys.readouterr().out


def test_ticker_rows_join_the_computed_ones_unless_the_code_is_disputed(monkeypatch):
    monkeypatch.setattr(feed_sources.usd_ticker, "fetch", lambda session, stats: {"btc": 7.0})
    btc = {**coin("btc"), "kind": "crypto", "quote": "usd"}
    instruments = [coin("usd"), coin("pln", computed=True), btc]
    snapshot = {"rates": [priced("usd")]}
    assert mod.add_tickers(None, snapshot, [priced("pln")], {}, instruments) == ({"btc": 7.0}, ({}, {}))
    assert [r["code"] for r in snapshot["rates"]] == ["usd", "pln", "btc"]
    disputed = {"rates": [priced("usd")]}
    mod.add_tickers(None, disputed, [], {"btc": {LIVE}}, instruments)
    assert [r["code"] for r in disputed["rates"]] == ["usd"]
