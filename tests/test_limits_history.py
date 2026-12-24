import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import feed_history
import feed_sources
import gheymat_snapshot as mod

AT = datetime(2026, 1, 20, 12, tzinfo=timezone.utc)


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(AT.timestamp(), tz)


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(feed_history, "datetime", Frozen)


def ago(**span):
    return (AT - timedelta(**span)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def disk(monkeypatch):
    docs = {}
    monkeypatch.setattr(feed_history, "load_published", lambda out, logical, sealer: docs.get(logical))
    monkeypatch.setattr(feed_history, "write", lambda path, doc: docs.__setitem__(path.as_posix().split("out/")[1], doc))
    return docs


def test_the_limits_do_not_drift():
    assert (feed_history.ARCHIVE_START, feed_history.BLOCK_RUN, feed_history.ARCHIVE_GUARD_DAYS) == ("2012-10-09", 4, 1000)
    assert (feed_history.INTRADAY_DAYS, feed_history.INTRADAY_MIN_GAP) == (7, 150)


def test_the_daily_record_is_read_or_started(disk, tmp_path):
    empty = {"start": "2012-10-09", "codes": {}}
    disk["v1/daily.json"] = {"start": "2020-01-01", "codes": {"usd": {}}}
    assert mod.load_daily(tmp_path) == {"start": "2020-01-01", "codes": {"usd": {}}}
    for broken in (None, {"start": 5, "codes": {}}, {"start": "2020-01-01", "codes": []}):
        disk["v1/daily.json"] = broken
        assert mod.load_daily(tmp_path) == empty


def test_a_day_needs_one_side():
    daily = {"codes": {}}
    feed_history.merge_day(daily, "d", {"usd": (None, None), "eur": (None, 5), "gbp": (4, None)})
    assert daily == {"codes": {"eur": {"d": [None, 5]}, "gbp": {"d": [4, None]}}}


def test_history_files_are_counted(disk, tmp_path):
    codes = {"usd": {"b": [1, 2], "a": [3, None]}, "eur": {"a": [1, 1]}, "gbp": {"a": [None, 0]}}
    assert feed_history.write_history_files(tmp_path / "out", {"codes": codes}) == 2
    assert disk["v1/history/usd"] == {"code": "usd", "days": 2, "points": [
        {"date": "a", "price": 3.0, "buy": 3, "sell": None}, {"date": "b", "price": 2.0, "buy": 1, "sell": 2}]}
    assert set(disk) == {"v1/history/usd", "v1/history/eur"}


def test_older_days_stop_at_the_start():
    daily = {"start": "2026-01-03", "codes": {"usd": {"2026-01-05": [1, 1]}}}
    assert feed_history.backfill_dates(daily, 9) == ["2026-01-04", "2026-01-03"]


def table(*rows):
    return "<table>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows) + "</table>"


def test_an_archive_page_is_read_row_by_row():
    page = "2026-01-05" + table(("Code", "Name", "Sell", "Buy"), ("USD", "x", "12", "11"), ("EUR", "x", "14", "13"), ("GBP", "x", "1"))
    page += table() + table(("Gold Coins", "Sell", "Buy"), ("Azadi", "22", "21"), ("Emami", "24", "23"), ("Other", "1", "2"), ("Gerami", "9"))
    assert feed_sources.parse_archive(page) == ("2026-01-05", {"usd": (11, 12), "eur": (13, 14), "azadi": (21, 22), "emami": (23, 24)})
    assert feed_sources.parse_archive("none") == (None, {})


def daily_of(days):
    return {"start": "2012-10-09", "codes": {"usd": {str(n): [1, 1] for n in range(days)}}}


@pytest.mark.parametrize("before, now, shrank", [
    (1000, 499, True), (1000, 500, False), (999, 1, False), (1001, 499, True), (1001, 500, False), (True, 0, False), ("1000", 0, False),
])
def test_an_archive_may_not_halve(disk, tmp_path, before, now, shrank):
    disk["health"] = {"archiveDays": before}
    assert mod.archive_shrank(tmp_path, daily_of(now)) == ((before, now) if shrank else None)


BAD_PRICES = [0, -1, True, None, "5"]


def test_live_prices_come_from_known_fiat_and_coins():
    codes = {"codes": {c: {} for c in ("usd", "eur", "azadi", "gram", *map(str, range(5)))}}
    rates = [{"code": "usd", "kind": "currency", "sell": 0.5, "buy": 9}, {"code": "eur", "kind": "currency", "sell": None, "buy": 4},
             {"code": "azadi", "kind": "coin", "sell": 7}, {"code": "gram", "kind": "gold", "sell": 7},
             {"code": "gbp", "kind": "currency", "sell": 7}, None]
    rates += [{"code": str(n), "kind": "currency", "sell": bad} for n, bad in enumerate(BAD_PRICES)]
    assert mod.live_prices_for(rates, codes) == {"usd": 0.5, "eur": 4.0, "azadi": 7.0}
    assert mod.live_prices_for(rates, {}) == {}


def test_crypto_prices_come_from_crypto_rows():
    rates = [{"code": "btc", "kind": "crypto", "price": 0.5}, {"code": "usd", "kind": "currency", "price": 5}]
    rates += [{"code": str(n), "kind": "crypto", "price": bad} for n, bad in enumerate(BAD_PRICES)]
    assert mod.crypto_prices_for(rates) == {"btc": 0.5}


@pytest.fixture
def archive(monkeypatch):
    waits, spans = [], []
    monkeypatch.setattr(mod.time, "sleep", waits.append)
    monkeypatch.setattr(feed_history.random, "uniform", lambda *span: spans.append(span) or 0.25)

    def fill(values, pace=1.0):
        daily = {"codes": {}}
        days = [f"2026-01-{n + 1:02d}" for n in range(len(values))]
        pages = dict(zip(days, values))
        count = feed_history.fill_days(None, daily, days, pace, lambda day: (day, {str(c): (pages[day], 1) for c in range(20)}))
        return count, sorted(mod.known_dates(daily))
    return fill, waits, spans


def test_archive_days_are_paced(archive):
    fill, waits, spans = archive
    assert fill([1, 2, 3, 4, 5, 6, 7])[0] == 7
    assert waits == [1.25] * 7 and set(spans) == {(-0.4, 0.6)}
    fill([1], pace=-5)
    assert waits[-1] == 0.0


@pytest.mark.parametrize("shown, count, fetched", [("d", 20, 1), ("d", 19, 0), ("other", 20, 0)])
def test_a_page_must_show_its_day_and_twenty_values(archive, shown, count, fetched):
    page = (shown, {str(n): (1, 1) for n in range(count)})
    assert feed_history.fill_days(None, {"codes": {}}, ["d"], 0, lambda day: page) == fetched


def test_five_identical_days_are_thrown_away(archive, capsys):
    fill, _, _ = archive
    assert fill([1, 2, 2, 2, 2]) == (5, [f"2026-01-0{n}" for n in range(1, 6)])
    assert fill([1, 2, 2, 2, 2, 2, 3]) == (1, ["2026-01-01"])
    assert "archive: 5 identical payloads ending 2026-01-06" in capsys.readouterr().err


def item(code, days, price=2):
    return {"ab": code, "ps": [{"ts": f"{d}T00:00", "sp": price} for d in days]}


def test_long_history_needs_ten_prices(disk, tmp_path, monkeypatch):
    monkeypatch.setattr(feed_history.rebuild_long_history, "enabled", lambda: False)
    days = [f"2017-12-{n}" for n in range(22, 32)] + ["2018-01-01"]
    broken = {"ps": [{"sp": 2, "ts": "2020-01-01T"}, {"sp": 2}, {"ts": "2020-01-01T"}]}
    data = [item("usd", days, 5), item("eur", days, 3), item("gbp", days[:10], 5), item("cad", days[:9], 3),
            item("chf", days, 5), {**item(None, days)}]
    data[1]["ps"] += broken["ps"][1:] + [{"bp": 4, "ts": "2016-01-01T"}]
    source = tmp_path / "all.json"
    source.write_text(json.dumps(data))
    assert feed_history.write_long_history(tmp_path / "out", source, {"eur": 10}) == 4
    got = {k.rsplit("/", 1)[1]: v for k, v in disk.items()}
    assert got["usd"] == {"code": "usd", "days": 11, "points": [{"date": d, "price": 5.0} for d in days], "source": "coarse-archive"}
    assert got["eur"]["points"][:2] == [{"date": "2016-01-01", "price": 40.0}, {"date": days[0], "price": 30.0}]
    assert got["eur"]["days"] == 12 and got["gbp"]["points"] == [] and set(got) == {"usd", "eur", "gbp", "chf"}
    assert got["chf"]["points"] == [{"date": "2018-01-01", "price": 5.0}]


def test_a_rebuilt_long_history_lists_gaps_over_all_points(disk, tmp_path, monkeypatch):
    rebuild = feed_history.rebuild_long_history
    points = [{"date": f"2020-01-{n}", "price": 1} for n in range(10, 20)]
    monkeypatch.setattr(rebuild, "enabled", lambda: True)
    monkeypatch.setattr(rebuild, "observed_points", lambda *a: points)
    monkeypatch.setattr(rebuild, "derived_points", lambda *a: ["derived"])
    monkeypatch.setattr(rebuild, "gaps", lambda code, all_points: all_points)
    source = tmp_path / "all.json"
    source.write_text(json.dumps([item("usd", ["2020-01-10"])]))
    assert feed_history.write_long_history(tmp_path / "out", source) == 1
    assert disk["v1/longhistory/usd"]["gaps"] == [*points, "derived"]


def test_long_history_without_a_readable_archive(tmp_path):
    assert feed_history.write_long_history(tmp_path, tmp_path / "none") == 0
    (tmp_path / "bad").write_text("{")
    assert feed_history.write_long_history(tmp_path, tmp_path / "bad") == 0


@pytest.mark.parametrize("value, stamp", [
    ("2026-01-01T03:30:00+03:30", "2026-01-01T00:00:00Z"), ("2026-01-01T05:00:00", "2026-01-01T05:00:00Z"),
    ("2026-01-01T05:00:00Z", "2026-01-01T05:00:00Z"),
])
def test_stamps_become_utc(value, stamp):
    assert feed_history._utc_stamp(value) == stamp


ENTRY = {"codes": ["usd"], "from": "2026-01-01T00:00:00Z", "to": "2026-01-02T00:00:00Z"}


@pytest.mark.parametrize("change, fine", [
    ({}, True), ({"belowFactor": 0.5}, True), ({"belowFactor": 0}, False), ({"belowFactor": -1}, False),
    ({"belowFactor": True}, False), ({"belowFactor": "2"}, False), ({"codes": "usd"}, False), ({"codes": ["usd", 5]}, False),
    ({"from": 5}, False),
])
def test_repairs_are_checked(tmp_path, capsys, change, fine):
    path = tmp_path / "repairs.json"
    path.write_text(json.dumps([{**ENTRY, **change}]))
    want = [{**ENTRY, "codes": {"usd"}, "belowFactor": change.get("belowFactor")}] if fine else []
    assert feed_history.load_repairs(path) == want
    assert ("ignored" in capsys.readouterr().err) is not fine


def test_repairs_need_a_list_and_may_be_absent(tmp_path, capsys):
    assert feed_history.load_repairs(tmp_path / "none") == [] and capsys.readouterr().err == ""
    path = tmp_path / "repairs.json"
    path.write_text("{}")
    assert feed_history.load_repairs(path) == [] and "not a JSON list" in capsys.readouterr().err


def repair(factor=None, codes=("usd",), start="b", end="d"):
    return {"codes": set(codes), "from": start, "to": end, "belowFactor": factor}


def kept(repairs, reference=100.0, points=None):
    points = points or [{"ts": t, "sell": 10} for t in "abcd"]
    return feed_history.drop_repaired_points("usd", points, reference, repairs)


def test_a_repair_drops_its_own_time_span():
    points = [{"ts": t, "sell": 10} for t in "abcd"]
    assert kept([repair()]) == [points[0], points[3]]
    assert kept([repair(codes=("eur",))]) == points and kept([]) == points
    assert kept([repair(codes=("eur",)), repair()]) == [points[0], points[3]]
    assert kept([repair()], points=["text"]) == ["text"]


def test_a_repair_with_a_factor_drops_only_low_points():
    assert [p["ts"] for p in kept([repair(5)])] == ["a", "d"]
    assert len(kept([repair(10)])) == 4 and len(kept([repair(5)], None)) == 4
    assert kept([repair(5)], points=[{"ts": "c"}]) == [{"ts": "c"}]


def test_gaps_between_stamps():
    assert feed_history._gap_seconds("2026-01-01T00:02:30Z", "2026-01-01T00:00:00Z") == 150
    assert feed_history._gap_seconds("2026-01-01T00:02:30Z", None) is None


@pytest.fixture
def intraday(disk, monkeypatch, tmp_path):
    def go(old, stamp, live=None, repairs=(), **row):
        monkeypatch.setattr(feed_history, "load_repairs", lambda: list(repairs))
        disk["v1/intraday/usd"] = {"points": [{"ts": t, "sell": 10} for t in old]}
        rate = {"code": "usd", "buy": 1, "sell": 2, "price": None, **row}
        count = mod.append_intraday(tmp_path / "out", {"fetchedAt": stamp, "rates": [rate]}, None, live)
        return count, [p["ts"] for p in disk["v1/intraday/usd"]["points"]]
    return go


def test_a_new_point_keeps_seven_days(intraday, disk):
    edge, past, now = ago(days=7), ago(days=7, seconds=1), ago(seconds=0)
    assert intraday([past, edge], now) == (1, [edge, now])
    assert disk["v1/intraday/usd"]["days"] == 7
    assert disk["v1/intraday/usd"]["points"][-1] == {"ts": now, "buy": 1, "sell": 2, "price": None}
    assert intraday([past, now], now) == (0, [past, now])
    assert intraday([edge], now, computed=True) == (0, [edge])


@pytest.mark.parametrize("gap, live, added", [(150, True, True), (149, True, False), (149, False, True)])
def test_live_points_keep_their_distance(intraday, gap, live, added):
    now, last, earlier = ago(seconds=0), ago(seconds=gap), ago(hours=1)
    assert intraday([earlier, last], now, now if live else "other")[0] == int(added)
    assert intraday([earlier, last], now)[0] == 1


def test_a_live_point_follows_an_unreadable_stamp(intraday):
    now = ago(seconds=0)
    assert intraday(["2026"], now, now) == (1, [now])


def test_only_repairs_inside_the_window_apply(intraday):
    now, old = ago(seconds=0), ago(days=8)
    for end, count in ((ago(days=7), 0), (ago(days=6), 1)):
        got = intraday([old, now], now, repairs=[repair(start=ago(days=9), end=end)])
        assert got == (count, [now] if count else [old, now])


def history_run(monkeypatch, tmp_path, quiet=False, history=True, backfill=0, broken=False):
    asked = {}
    monkeypatch.setattr(feed_history, "fill_days", lambda session, daily, dates, pace: asked.setdefault("dates", dates) and 0 or 0)
    monkeypatch.setattr(feed_history, "save_daily", lambda *a: None)
    monkeypatch.setattr(feed_history, "write_history_files", lambda *a: 0)
    monkeypatch.setattr(feed_history, "write_long_history", lambda *a: 0)
    monkeypatch.setattr(feed_history.crypto_history, "run", lambda *a, **k: 1 / 0 if broken else 3)
    args = SimpleNamespace(history=history, backfill=backfill, pace=0)
    mod.history_step(args, tmp_path, None, {"start": "2026-01-01", "codes": {"usd": {"2026-01-10": [1, 1]}}},
                     [{"code": "usd", "unit": 1}], {}, quiet)
    return asked["dates"]


def test_the_history_step_asks_for_a_week_and_older_days(monkeypatch, tmp_path, capsys):
    week = [f"2026-01-{n}" for n in range(19, 12, -1)]
    assert history_run(monkeypatch, tmp_path) == week
    assert "history: 3 crypto files" in capsys.readouterr().out
    assert history_run(monkeypatch, tmp_path, backfill=2) == [*week, "2026-01-09", "2026-01-08"]
    assert history_run(monkeypatch, tmp_path, history=False) == []
    assert history_run(monkeypatch, tmp_path, history=False, backfill=1, broken=True) == ["2026-01-09"]
    assert "history: 0 crypto files" in capsys.readouterr().out
    asked = []
    monkeypatch.setattr(feed_history, "backfill_dates", lambda *a: asked.append(a) or [])
    assert history_run(monkeypatch, tmp_path, quiet=True, backfill=2) == [] and asked == []
    assert "history: 0 crypto files" in capsys.readouterr().out
    history_run(monkeypatch, tmp_path)
    assert asked == []
