import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import gheymat_snapshot
import rebuild_long_history as r

YEARS = range(1978, 2018)


def _series(prices: dict) -> list[dict]:
    return [{"sp": price, "ts": f"{day}T00:00:00Z"} for day, price in prices.items()]


def _dollar() -> dict:
    return {f"{y}-12-05": 100 + y - 1978 for y in YEARS} | {f"2024-01-{d:02d}": 500 for d in range(1, 12)}


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv(r.SWITCH_ENV, "on")


def _publish(tmp_path, codes, world=None, units=None) -> dict:
    archive = tmp_path / "all.json"
    archive.write_text(json.dumps([{"ab": c, "ps": _series(_dollar())} for c in codes]), encoding="utf-8")
    if world is not None:
        (tmp_path / "world_rates.json").write_text(json.dumps(world), encoding="utf-8")
    gheymat_snapshot.write_long_history(tmp_path, archive, units)
    return {c: json.loads((tmp_path / "v1" / "longhistory" / c).read_text(encoding="utf-8")) for c in codes}


def test_switch_is_off_by_default_and_drops_copied_dollar_history(tmp_path, monkeypatch):
    monkeypatch.delenv(r.SWITCH_ENV, raising=False)
    world = {"gbp": {"series": "G", "quote": r.USD_PER_UNIT, "rates": {f"{y}-12-05": 1.5 for y in YEARS}}}
    doc = _publish(tmp_path, ["usd", "gbp"], world)["gbp"]
    assert set(doc) == {"code", "days", "points", "source"}
    assert doc["days"] == len(doc["points"]) == 11
    assert all(set(p) == {"date", "price"} for p in doc["points"])


def test_derived_point_publishes_no_series_or_raw_rate():
    world = {"gbp": {"series": "G", "quote": r.USD_PER_UNIT, "rates": {"2000-12-05": 1.5}}}
    point = r.derived_points("gbp", 1, {"2000-12-05": 800.0}, world)[0]
    assert set(point) == {"date", "price", "basis", "confidence"}


def test_copied_dollar_points_are_removed_before_2018_only(tmp_path, switched_on):
    docs = _publish(tmp_path, ["usd", "gram"])
    assert len(docs["usd"]["points"]) == 51 and docs["usd"]["gaps"] == [{"from": 2018, "to": 2023, "reason": "no-data"}]
    assert [p["date"][:4] for p in docs["gram"]["points"]] == ["2024"] * 11
    assert docs["gram"]["derived"] == []
    assert docs["gram"]["gaps"] == [{"from": 1978, "to": 2023, "reason": "no-data"}]
    assert {(p["basis"], p["confidence"]) for p in docs["usd"]["points"]} == {("observed", "unverified")}


def test_own_pre_2018_price_is_kept():
    item = {"ab": "gbp", "ps": _series({"2000-12-05": 1200.0, "2001-12-05": 800.0})}
    points = r.observed_points(item, {"2000-12-05": 800.0, "2001-12-05": 800.0})
    assert [(p["date"], p["price"]) for p in points] == [("2000-12-05", 1200.0)]


def test_both_quote_directions_and_unit_applied_once():
    dollar = {"2000-12-05": 800.0}
    world = {
        "jpy": {"series": "J", "quote": r.PER_USD, "rates": {"2000-12-04": 100.0}},
        "gbp": {"series": "G", "quote": r.USD_PER_UNIT, "rates": {"2000-12-05": 1.5}},
    }
    jpy = r.derived_points("jpy", 10, dollar, world)
    assert jpy[0]["price"] == 80.0 and jpy[0]["basis"] == "derived"
    assert r.derived_points("gbp", 1, dollar, world)[0]["price"] == 1200.0


def test_stale_rate_is_a_gap():
    world = {"cad": {"series": "C", "quote": r.PER_USD, "rates": {"2000-11-01": 1.5}}}
    assert r.derived_points("cad", 1, {"2000-12-05": 800.0}, world) == []


def test_euro_is_not_derived_before_1999(tmp_path, switched_on):
    world = {"eur": {"series": "E", "quote": r.USD_PER_UNIT, "rates": {f"{y}-12-05": 1.1 for y in YEARS}}}
    eur = _publish(tmp_path, ["usd", "eur"], world)["eur"]
    assert eur["derived"][0]["date"] == "1999-12-05"
    assert eur["gaps"] == [{"from": 1978, "to": 1998, "reason": "not-yet-issued"},
                           {"from": 2018, "to": 2023, "reason": "no-data"}]
    assert not any(p["date"] < "2018" for p in eur["points"])


def test_real_archive_has_no_copied_points():
    data = json.loads((r.ARCHIVE / "all.json").read_text(encoding="utf-8"))
    dollar = r.dollar_points(data)
    for item in data:
        if item["ab"] == "usd":
            continue
        points = r.observed_points(item, dollar)
        assert len(points) >= 10
        assert all(p["date"] >= r.CUTOFF for p in points)


def test_committed_world_rates_give_derived_yen():
    data = json.loads((r.ARCHIVE / "all.json").read_text(encoding="utf-8"))
    world = r.load_world(r.ARCHIVE / "world_rates.json")
    dollar = r.dollar_points(data)
    point = r.derived_points("jpy", 10, dollar, world)[-1]
    assert point["date"] == "2017-12-05"
    assert point["price"] == round(dollar["2017-12-05"] / world["jpy"]["rates"]["2017-12-05"] * 10, 4)


def test_import_fred_keeps_only_needed_days(tmp_path):
    (tmp_path / "DEXJPUS.csv").write_text(
        "observation_date,DEXJPUS\n2000-12-04,100\n2000-12-05,\n2000-12-20,101\n", encoding="utf-8")
    world = r.import_fred(tmp_path, ["2000-12-05"])
    assert world == {"jpy": {"series": "DEXJPUS", "quote": r.PER_USD, "rates": {"2000-12-04": 100.0}}}
