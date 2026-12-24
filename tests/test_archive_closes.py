import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import accuracy_report as ar
import forecast_report
import gheymat_ai
import feed_history
import feed_publish

BAD = [-1, 0, math.nan, math.inf, -math.inf, True, "x", None]
PARSERS = [gheymat_ai.points_from_series, forecast_report.points_from_daily]


def bad_pair(bad):
    return [None if bad is None else 3, bad]


def series_with(bad):
    return {"2026-01-01": [1, 2], "2026-01-02": bad_pair(bad), "2026-01-03": [4.5, None]}


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("parse", PARSERS)
def test_an_invalid_close_drops_only_its_day(parse, bad):
    assert parse(series_with(bad)) == [{"date": "2026-01-01", "price": 2.0}, {"date": "2026-01-03", "price": 4.5}]


@pytest.mark.parametrize("bad", BAD)
def test_the_report_reads_an_invalid_close_as_missing(bad):
    series = series_with(bad)
    assert [ar._close(series[day]) for day in sorted(series)] == [2, None, 4.5]
    assert ar.quality(series)["badCloses"] == 1


@pytest.mark.parametrize("bad", BAD)
def test_published_history_ends_where_the_forecast_basis_does(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(feed_publish, "SEALER", None)
    series = {"2026-01-01": [1, 2], "2026-01-02": [3, 4.5], "2026-01-03": bad_pair(bad)}
    feed_history.write_history_files(tmp_path, {"codes": {"usd": series}})
    doc = json.loads((tmp_path / "v1" / "history" / "usd").read_text(encoding="utf-8"))
    basis = gheymat_ai.points_from_series(series)[-1]
    assert {"date": doc["points"][-1]["date"], "price": doc["points"][-1]["price"]} == basis
