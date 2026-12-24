import json
from datetime import datetime, timedelta, timezone

import pytest

import live_guard
import feed_sources
from test_live_first import mod

AT = datetime(2026, 11, 7, 12, 0, 0, tzinfo=timezone.utc)
LIVE, PRIMARY = mod.LIVE_NAME, mod.PRIMARY_NAME


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(AT.timestamp(), tz)


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(feed_sources, "datetime", Frozen)


def ago(seconds):
    return (AT - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ins(code, kind="currency", unit=1, quote="toman", key="same", computed=False):
    return {"code": code, "kind": kind, "unit": unit, "quote": quote, "bonbast_key": code if key == "same" else key,
            "computed": computed, "en": code.upper(), "fa": code, "flag": "x"}


def sides(snapshot):
    return {r["code"]: (r["buy"], r["sell"], r["price"]) for r in snapshot["rates"]}


def test_publish_floor_is_twenty_nine_direct_rates():
    assert feed_sources.MIN_DIRECT == 29


@pytest.mark.parametrize("kind,sell_key", [("currency", "a1"), ("coin", "a")])
@pytest.mark.parametrize("sell,buy,expected", [
    ("7", "5", (5, 7, None)), ("7", None, (None, 7, None)), (None, "5", (5, None, None)), ("0", "5", (5, None, None)),
    ("0", "0", None), (None, None, None), ("-7", "5", None), ("7", "-5", None),
])
def test_two_sided_row_needs_one_side_and_no_broken_side(kind, sell_key, sell, buy, expected):
    got = sides(feed_sources.build_snapshot({sell_key: sell, "a2": buy}, [ins("a", kind)]))
    assert got == ({} if expected is None else {"a": expected})


def test_single_price_rows_and_rows_without_a_source_key():
    instruments = [ins("gold", "gold"), ins("empty", "gold"), ins("other", "gold", key=None)]
    snapshot = feed_sources.build_snapshot({"gold": "4094.2", "empty": "0", None: "9", "last_modified": "m"}, instruments)
    assert sides(snapshot) == {"gold": (None, None, 4094.2)}
    assert snapshot["sourceModified"] == "m"


def test_a_time_up_to_five_minutes_ahead_counts_as_now(frozen):
    assert feed_sources.normalize_ts(ago(-300)) == ago(0)
    assert feed_sources.normalize_ts(ago(-301)) is None
    assert feed_sources.normalize_ts(ago(0)) == ago(0)


def test_times_are_read_in_their_own_zone_and_without_one_as_utc(frozen):
    assert feed_sources.normalize_ts("2026-11-07T13:30:00+03:30") == "2026-11-07T10:00:00Z"
    assert feed_sources.normalize_ts("2026-11-07T10:00:00") == "2026-11-07T10:00:00Z"
    assert feed_sources.normalize_ts(5) is None


def test_age_counts_seconds_up_from_the_stamp(frozen):
    assert mod.age_seconds(ago(90)) == 90


def test_mark_is_the_newest_latest_point_and_skips_broken_rows(frozen):
    rows = [{"ps": [{"ts": ago(50)}, {"ts": ago(10)}]}, {"ps": [{"ts": ago(40)}]}, {"ps": []}, {"ps": ["x"]}, "row"]
    assert mod.hansha_mark(rows) == ago(40)
    assert mod.hansha_mark([]) is None


def primary_row(code, age=60, **values):
    return {"ab": code, "ps": [{"ts": ago(age), **values}]}


def test_primary_rows_are_scaled_by_unit_and_incomplete_rows_are_dropped(frozen):
    instruments = [ins("a", unit=10), ins("coin", "coin"), ins("gold", "gold", unit=2), ins("nobuy"), ins("nosell"),
                   ins("noprice", "gold"), ins("empty"), ins("text"), ins("late"), ins("calc", computed=True),
                   ins("dollar", "crypto", quote="usd"), ins("missing")]
    both = {"bp": 5.0, "sp": 7.0}
    rows = [primary_row("a", **both), primary_row("coin", **both), primary_row("gold", sp=7.0),
            primary_row("nobuy", sp=7.0), primary_row("nosell", bp=5.0), primary_row("noprice", bp=5.0),
            {"ab": "empty", "ps": []}, {"ab": "text", "ps": ["x"]}, {"ab": "late", "ps": [{"ts": "soon", **both}]},
            primary_row("calc", **both), primary_row("dollar", **both), "junk", {"ab": 3}]
    snapshot = feed_sources.build_hansha_snapshot(rows, instruments)
    assert sides(snapshot) == {"a": (50, 70, None), "coin": (5, 7, None), "gold": (None, None, 14.0)}
    assert snapshot["observed"] == dict.fromkeys(("a", "coin", "gold"), ago(60))


def test_primary_rows_half_an_hour_behind_the_newest_stay(frozen):
    rows = [primary_row("a", 60, bp=1, sp=2), primary_row("b", 1860, bp=1, sp=2), primary_row("c", 1861, bp=1, sp=2)]
    snapshot = feed_sources.build_hansha_snapshot(rows, [ins("a"), ins("b"), ins("c")])
    assert set(sides(snapshot)) == {"a", "b"}
    assert (snapshot["fetchedAt"], snapshot["sourceModified"]) == (ago(1860), ago(60))


def test_core_codes_have_a_source_key_and_are_not_computed():
    assert feed_sources.core_codes([ins("a"), ins("b", key=None), ins("c", computed=True)]) == {"a"}


def test_combining_counts_each_source_and_ages_by_the_right_rows():
    instruments = [ins("extra", key=None), ins("a"), ins("b"), ins("gone"), ins("calc", computed=True)]
    row = lambda code, sell: {"code": code, "sell": sell}
    first = {"source": "one", "fetchedAt": "03", "sourceModified": "m1", "observed": {"a": "05", "extra": "04"},
             "rates": [row("a", 1), row("extra", 2), row("calc", 3)]}
    second = {"source": "two", "fetchedAt": "06", "sourceModified": "m2", "rates": [row("a", 9), row("b", 4)]}
    snapshot, counts, observed = mod.combine_sources([first, second], instruments)
    assert snapshot["rates"] == [row("extra", 2), row("a", 1), row("b", 4)]
    assert counts == {"one": 3, "two": 1} and (snapshot["source"], snapshot["sourceModified"]) == ("one", "m1")
    assert observed == {"extra": "04", "a": "05", "b": "06"}
    assert snapshot["fetchedAt"] == "03"
    assert mod.combine_sources([first, second], instruments, live_first=True)[0]["fetchedAt"] == "05"


def test_combining_nothing_is_an_empty_snapshot():
    snapshot, counts, observed = mod.combine_sources([], [ins("a")])
    assert (snapshot["source"], snapshot["rates"], counts, observed) == ("none", [], {}, {})


CALC = [ins("low", computed=True), ins("zero", computed=True), ins("gone", computed=True), ins("direct")]


def test_cross_rates_divide_by_the_table_value():
    table = {"EUR": 1.0, "low": 0.5, "zero": 0.0, "direct": 2.0}
    (row,) = feed_sources.compute_cross_rates(table, 100, 110, CALC)
    assert (row["code"], row["buy"], row["sell"], row["computed"]) == ("low", 200, 220, True)


@pytest.mark.parametrize("table,buy,sell", [
    ({"EUR": 1.0, "low": 0.5}, None, 110), ({"EUR": 1.0, "low": 0.5}, 100, None), ({"EUR": 1.5, "low": 0.5}, 100, 110),
    ({"EUR": 1.0, "low": 0.5}, 1e308, 110), ({"EUR": 1.0, "low": float("nan")}, 100, 110),
])
def test_no_cross_rate_from_a_broken_pivot_or_value(table, buy, sell):
    assert feed_sources.compute_cross_rates(table, buy, sell, CALC) == []


def test_converter_table_keeps_the_numbers_only():
    assert feed_sources.parse_converter_table({"eur": "1", "bad": "x", "none": None}) == {"EUR": 1.0}
    assert feed_sources.parse_converter_table(["eur"]) is None


def euro(source):
    return {"source": source, "fetchedAt": "x", "rates": [{"code": "usd", "buy": 1, "sell": 2},
                                                           {"code": "eur", "buy": 5, "sell": 7}]}


def test_pivot_is_the_live_euro_row_and_a_quiet_source_is_not_asked(monkeypatch):
    asked = []

    def fetch(name, session, instruments):
        asked.append(name)
        return euro(LIVE)

    assert feed_sources.bonbast_eur_row([euro(PRIMARY), euro(LIVE)])["code"] == "eur"
    assert feed_sources.cross_rate_pivot(None, [euro(LIVE)], [], 1000, fetch)["sell"] == 7 and asked == []
    assert feed_sources.cross_rate_pivot(None, [euro(PRIMARY)], [], 1000, fetch)["sell"] == 7 and asked == [LIVE]
    monkeypatch.setattr(feed_sources, "_LIVE_STATE", live_guard.record_block(live_guard.new_state(), 1000, "token", None))
    assert feed_sources.cross_rate_pivot(None, [euro(PRIMARY)], [], 1001, fetch) is None and asked == [LIVE]


def test_computed_rows_need_both_euro_sides_before_asking():
    asked = []

    def table(session):
        asked.append(session)
        return {"EUR": 1.0, "low": 0.5}

    row = lambda buy, sell: [{"code": "usd", "buy": 1, "sell": 1}, {"code": "eur", "buy": buy, "sell": sell}]
    for direct in ([], row(None, 110), row(100, None)):
        assert feed_sources.fetch_computed_rates("s", direct, CALC, table) == []
    assert asked == []
    assert feed_sources.fetch_computed_rates("s", row(100, 110), CALC, lambda session: None) == []
    assert [r["code"] for r in feed_sources.fetch_computed_rates("s", row(100, 110), CALC, table)] == ["low"]


def test_merging_follows_the_instrument_order():
    direct = [{"code": "direct"}]
    assert feed_sources.merge_rates(direct, [], CALC) is direct
    assert feed_sources.merge_rates(direct, [{"code": "low"}], CALC) == [{"code": "low"}, {"code": "direct"}]


DAY = datetime(2026, 12, 23, 0, 0, 3, tzinfo=timezone.utc).timestamp()


class Feed:
    def __init__(self, **change):
        self.row, self.timeouts = {"base": "EUR", "quote": "SYP", "date": "2026-12-22", "rate": 130.5, **change}, []

    def get(self, url, timeout=None):
        self.timeouts.append(timeout)
        return self

    def raise_for_status(self):
        pass

    def json(self):
        return [self.row]


def saved(tmp_path, **values):
    (tmp_path / feed_sources.POUND_FILE).write_text(json.dumps({"tried": 0, "day": "2026-12-22", "rate": 130.5, **values}),
                                           encoding="utf-8")


def test_pound_rate_is_saved_in_a_new_folder(tmp_path):
    feed, folder = Feed(), tmp_path / "new" / "state"
    assert feed_sources.read_pound(folder / feed_sources.POUND_FILE) == (0.0, "", 0.0)
    mod.refresh_pound_rate(feed, folder, DAY)
    assert feed_sources.read_pound(folder / feed_sources.POUND_FILE) == (DAY, "2026-12-22", 130.5)
    assert feed.timeouts == [5]
    mod.refresh_pound_rate(feed, None, DAY)
    assert feed.timeouts == [5]


@pytest.mark.parametrize("since,asks", [(0, 0), (21599, 0), (21600, 1), (-1, 1)])
def test_pound_rate_is_asked_every_six_hours(tmp_path, since, asks):
    saved(tmp_path, tried=DAY - since)
    feed = Feed()
    mod.refresh_pound_rate(feed, tmp_path, DAY)
    assert len(feed.timeouts) == asks


@pytest.mark.parametrize("change,kept", [
    ({"rate": 80}, True), ({"rate": 260}, True), ({"rate": 79.5}, False), ({"rate": 260.5}, False),
    ({"base": "USD"}, False), ({"quote": "TRY"}, False),
])
def test_only_a_plausible_euro_to_pound_row_is_saved(tmp_path, change, kept):
    mod.refresh_pound_rate(Feed(**change), tmp_path, DAY)
    assert (feed_sources.read_pound(tmp_path / feed_sources.POUND_FILE)[2] > 0) is kept


@pytest.mark.parametrize("change,expected", [
    ({"day": "2026-12-16"}, 130.5), ({"day": "2026-12-15"}, None), ({"rate": 80}, 80.0), ({"rate": 260}, 260.0),
    ({"rate": 79.5}, None), ({"rate": 260.5}, None),
])
def test_saved_pound_rate_expires_after_a_week_and_must_be_plausible(tmp_path, change, expected):
    saved(tmp_path, **change)
    assert feed_sources.pound_rate(tmp_path, DAY) == expected
    assert feed_sources.pound_rate(None, DAY) is None


def test_a_refusal_names_its_reason(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(mod, "archive_shrank", lambda out, daily: (4000, 9))
    enough = {"rates": [{}] * feed_sources.MIN_DIRECT}
    assert mod.refusal({"rates": enough["rates"][1:]}, tmp_path, {}) == 2
    assert f"only {feed_sources.MIN_DIRECT - 1} rates" in capsys.readouterr().err
    assert mod.refusal(enough, tmp_path, {}) == 3
    assert "shrank from 4000 to 9 days" in capsys.readouterr().err
    monkeypatch.setattr(mod, "archive_shrank", lambda out, daily: None)
    assert mod.refusal(enough, tmp_path, {}) is None
