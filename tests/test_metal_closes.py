import json
import pathlib
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import archive_store
import metal_closes as mc

D1 = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)
D1_LATE = datetime(2026, 11, 18, 17, 0, tzinfo=timezone.utc)
D2 = datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc)


def rates(gram, azadi_sell):
    return [{"code": "gram", "kind": "gold", "price": gram, "buy": None, "sell": None},
            {"code": "azadi", "kind": "coin", "price": None, "buy": azadi_sell - 100, "sell": azadi_sell},
            {"code": "usd", "kind": "currency", "buy": 1, "sell": 2, "price": None}]


class Disk:
    def __init__(self, docs=None):
        self.docs = dict(docs or {})
        self.writes = []

    def load(self, logical):
        return self.docs.get(logical)

    def write(self, logical, obj):
        self.docs[logical] = obj
        self.writes.append(logical)


def run(tmp, disk, rows, now):
    return mc.run(str(tmp), rows, now, disk.load, disk.write, log=lambda *_: None)


def test_today_is_not_published_and_only_gold_and_coins_recorded(tmp_path):
    disk = Disk()
    assert run(tmp_path, disk, rates(1000.0, 5000.0), D1) == 0
    assert disk.writes == []
    rec = archive_store.load(str(tmp_path), mc.NAME)
    assert set(rec[0]["codes"]) == {"gram", "azadi"}


def test_close_is_last_value_of_day_then_frozen_and_idempotent(tmp_path):
    disk = Disk()
    run(tmp_path, disk, rates(1000.0, 5000.0), D1)
    run(tmp_path, disk, rates(1100.0, 5200.0), D1_LATE)
    assert run(tmp_path, disk, rates(1300.0, 5600.0), D2) == 2
    gram = disk.docs["v1/history/gram"]
    assert gram == {"code": "gram", "days": 1, "points": [{"date": "2026-11-18", "price": 1100.0}]}
    azadi = disk.docs["v1/history/azadi"]["points"][0]
    assert azadi == {"date": "2026-11-18", "price": 5200.0, "buy": 5100.0, "sell": 5200.0}
    before = list(disk.writes)
    assert run(tmp_path, disk, rates(1400.0, 5700.0), D2) == 0
    assert disk.writes == before
    assert [p["price"] for p in disk.docs["v1/history/gram"]["points"]] == [1100.0]


def test_next_day_appends_and_absent_codes_have_no_doc(tmp_path):
    disk = Disk()
    run(tmp_path, disk, rates(1000.0, 5000.0), D1)
    run(tmp_path, disk, rates(1300.0, 5600.0), D2)
    d3 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    run(tmp_path, disk, rates(1400.0, 5700.0), d3)
    assert [p["date"] for p in disk.docs["v1/history/gram"]["points"]] == ["2026-11-18", "2026-11-19"]
    assert "v1/history/mithqal" not in disk.docs and "v1/history/usd" not in disk.docs


def test_existing_history_points_win_and_are_kept(tmp_path):
    old = {"code": "gram", "days": 1, "points": [{"date": "2026-11-18", "price": 999.0}]}
    disk = Disk({"v1/history/gram": old})
    run(tmp_path, disk, rates(1000.0, 5000.0), D1)
    run(tmp_path, disk, rates(1300.0, 5600.0), D2)
    d3 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    run(tmp_path, disk, rates(1400.0, 5700.0), d3)
    pts = disk.docs["v1/history/gram"]["points"]
    assert pts[0]["price"] == 999.0 and [p["date"] for p in pts] == ["2026-11-18", "2026-11-19"]


def test_no_state_dir_does_nothing():
    disk = Disk()
    assert mc.run(None, rates(1.0, 2.0), D1, disk.load, disk.write) == 0


def test_coin_buy_sell_are_ints(tmp_path):
    disk = Disk()
    run(tmp_path, disk, rates(1000.0, 5000.0), D1)
    run(tmp_path, disk, rates(1300.0, 5600.0), D2)
    p = disk.docs["v1/history/azadi"]["points"][0]
    assert type(p["buy"]) is int and type(p["sell"]) is int and isinstance(p["price"], float)


def test_codes_in_daily_are_left_to_history_writer(tmp_path):
    disk = Disk()
    mc.run(str(tmp_path), rates(1000.0, 5000.0), D1, disk.load, disk.write, log=lambda *_: None, known={"azadi"})
    mc.run(str(tmp_path), rates(1300.0, 5600.0), D2, disk.load, disk.write, log=lambda *_: None, known={"azadi"})
    assert "v1/history/azadi" not in disk.docs and "v1/history/gram" in disk.docs


def test_currency_and_existing_coin_series_untouched(tmp_path):
    usd = {"code": "usd", "days": 1, "points": [{"date": "2026-11-17", "price": 5.0}]}
    azadi = {"code": "azadi", "days": 1, "points": [{"date": "2026-11-17", "price": 9.0, "buy": 8, "sell": 9}]}
    disk = Disk({"v1/history/usd": usd, "v1/history/azadi": azadi})
    run(tmp_path, disk, rates(1000.0, 5000.0), D1)
    run(tmp_path, disk, rates(1300.0, 5600.0), D2)
    assert disk.docs["v1/history/usd"] == usd and "v1/history/usd" not in disk.writes
    assert disk.docs["v1/history/azadi"]["points"][0] == azadi["points"][0]


def archive_day(sell, **overrides):
    row = {key: {"buy": sell - 10, "sell": sell} for key in mc.SOURCE_KEYS.values()}
    row.update(overrides)
    return row


def archive_days(sells):
    return {f"2020/01/{i + 1:02d}": archive_day(s) for i, s in enumerate(sells)}


def dates_of(records, code):
    return [r["date"] for r in records if code in r["codes"]]


def test_clean_drops_a_lone_spike_and_keeps_a_lasting_jump():
    raw = archive_days([1000, 1001, 1002, 1003, 1004])
    raw["2020/01/03"]["emami1"] = {"buy": 1290, "sell": 1300}
    records, dropped = mc.clean(raw)
    assert ("2020-01-03", "emami", "spike") in dropped
    assert "2020-01-03" not in dates_of(records, "emami") and "2020-01-03" in dates_of(records, "azadi")
    records, dropped = mc.clean(archive_days([1000, 1001, 1300, 1301, 1302]))
    assert dropped == [] and len(records) == 5


def test_clean_keeps_a_spike_that_all_coins_share():
    records, dropped = mc.clean(archive_days([1000, 1001, 1300, 1002, 1003]))
    assert dropped == [] and len(records) == 5


def test_clean_drops_a_two_day_bad_run_of_one_coin():
    raw = archive_days([1000, 1001, 1002, 1003, 1004, 1005])
    raw["2020/01/03"]["emami1"] = {"buy": 1290, "sell": 1300}
    raw["2020/01/04"]["emami1"] = {"buy": 1291, "sell": 1301}
    records, dropped = mc.clean(raw)
    assert dropped == [("2020-01-03", "emami", "spike"), ("2020-01-04", "emami", "spike")]
    assert "2020-01-03" in dates_of(records, "azadi")


def test_clean_leaves_gaps_for_stale_and_broken_rows():
    raw = archive_days([1000, 1000, 1002, 1003, 1004, 1005, 1006])
    raw["2020/01/04"]["azadi1_2"] = {"buy": 993, "sell": 100}
    raw["2020/01/05"]["azadi1_2"] = {"buy": 90, "sell": 100}
    raw["2020/01/06"]["azadi1g"] = {"sell": 0}
    records, dropped = mc.clean(raw)
    assert "2020-01-02" not in [r["date"] for r in records]
    assert ("2020-01-04", "half", "mismatch") in dropped
    assert ("2020-01-05", "half", "outlier") in dropped
    assert ("2020-01-06", "gerami", "invalid") in dropped


def test_clean_omits_a_buy_above_sell():
    raw = {"2020/01/01": archive_day(1000, emami1={"buy": 1100, "sell": 1000})}
    records, _ = mc.clean(raw)
    assert records[0]["codes"]["emami"] == {"buy": None, "sell": 1000}


def points(first, count, price):
    start = datetime(2026, 1, 1).date().toordinal() + first
    return [{"date": datetime.fromordinal(start + i).date().isoformat(), "price": price} for i in range(count)]


def test_join_marks_only_older_points_and_needs_an_agreeing_overlap():
    recorded = points(30, 20, 100.0)
    out = mc.join(recorded, points(0, 50, 101.0))
    assert [bool(p.get("backfill")) for p in out] == [True] * 30 + [False] * 20
    assert out[30:] == recorded
    assert mc.join(recorded, points(0, 50, 130.0)) == recorded
    assert mc.join(recorded, points(0, 30, 100.0)) == recorded


def test_join_refuses_a_gap_at_the_seam_that_the_whole_overlap_hides():
    recorded = points(30, 35, 100.0)
    older = points(0, 30, 101.0) + points(30, 14, 110.0) + points(44, 21, 100.0)
    assert mc.join(recorded, older) == recorded


def test_a_shorter_source_file_never_replaces_the_backfill(tmp_path):
    source = tmp_path / "source.json"
    args = ["--source", str(source), "--state-dir", str(tmp_path)]
    source.write_text(json.dumps(archive_days([1000, 1001, 1002])), encoding="utf-8")
    assert mc.main(args) == 0
    source.write_text("{}", encoding="utf-8")
    assert mc.main(args) == 1
    assert len(archive_store.load(str(tmp_path), mc.BACKFILL_NAME)) == 3


def seed_backfill(tmp):
    older = [{"date": p["date"], "codes": {"azadi": {"buy": 4900, "sell": 5000}}} for p in points(-30, 60, 1.0)]
    archive_store.write(str(tmp), mc.BACKFILL_NAME, older, 0)
    for p in points(0, 20, 1.0):
        archive_store.append(str(tmp), mc.NAME, {"date": p["date"], "codes": {
            "azadi": {"buy": 4900, "sell": 5000}, "gram": {"price": 1000.0}}})


def test_backfill_is_off_by_default_and_turning_it_off_removes_marked_points(tmp_path, monkeypatch):
    assert mc.HISTORY_BACKFILL_ENABLED is False
    seed_backfill(tmp_path)
    now = datetime(2026, 2, 15, 9, 0, tzinfo=timezone.utc)
    disk = Disk()
    run(tmp_path, disk, [], now)
    plain = disk.docs["v1/history/azadi"]
    assert not any("backfill" in p for p in plain["points"])
    monkeypatch.setattr(mc, "HISTORY_BACKFILL_ENABLED", True)
    run(tmp_path, disk, [], now)
    full = disk.docs["v1/history/azadi"]
    assert full["days"] == plain["days"] + 30
    assert [p for p in full["points"] if "backfill" not in p] == plain["points"]
    assert not any("backfill" in p for p in disk.docs["v1/history/gram"]["points"])
    monkeypatch.setattr(mc, "HISTORY_BACKFILL_ENABLED", False)
    run(tmp_path, disk, [], now)
    assert disk.docs["v1/history/azadi"] == plain
