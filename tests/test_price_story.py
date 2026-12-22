import pathlib
import sys
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import price_story

NOW = datetime(2026, 12, 22, 16, 10, tzinfo=timezone.utc)


def latest(age=5, **prices):
    rates = {"usd": 290000, "eur": 331000, "gbp": 382000, "try": 6790, **prices}
    return {"fetchedAt": (NOW - timedelta(minutes=age)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rates": [{"code": c, "sell": p} for c, p in rates.items()]}


def test_story_is_named_by_hour_and_story_sized(tmp_path):
    path = price_story.write(tmp_path, latest(), NOW)
    assert path == tmp_path / "social" / "rates-2026122216.jpg"
    assert Image.open(path).size == (1080, 1920)


def test_each_price_changes_the_picture(tmp_path):
    base = price_story.write(tmp_path / "a", latest(), NOW).read_bytes()
    for code in price_story.CODES:
        assert price_story.write(tmp_path / code, latest(**{code: 123456}), NOW).read_bytes() != base


def test_rows_follow_the_labels_on_the_background():
    assert price_story.CODES == ("usd", "eur", "gbp", "try")
    assert price_story.values(latest()["rates"]) == [290000, 331000, 382000, 6790]


@pytest.mark.parametrize("doc", [latest(age=31), latest(age=-1), latest(usd=None), latest(eur=0), latest(gbp=True)])
def test_old_or_missing_prices_write_nothing(tmp_path, doc):
    assert price_story.write(tmp_path, doc, NOW) is None
    assert not (tmp_path / "social").exists()
