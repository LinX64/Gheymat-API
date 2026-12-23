import json

import gheymat_snapshot as snap


def test_copied_dollar_points_are_dropped_before_2018(tmp_path):
    days = [f"{year}-12-05" for year in range(2008, 2018)]
    usd = [{"sp": 1000 + i, "ts": f"{d}T00:00:00Z"} for i, d in enumerate(days)]
    later = {"sp": 30000, "ts": "2021-07-05T00:00:00Z"}
    archive = tmp_path / "all.json"
    archive.write_text(json.dumps([{"ab": "usd", "ps": usd}, {"ab": "eur", "ps": usd + [later]}]))

    snap.write_long_history(tmp_path / "out", archive)

    read = lambda code: json.loads((tmp_path / "out" / "v1" / "longhistory" / code).read_text())["points"]
    assert len(read("usd")) == 10
    assert [p["date"] for p in read("eur")] == ["2021-07-05"]
