import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gold_night as study


def made(link):
    rng = np.random.default_rng(1)
    days = pd.date_range("2021-11-11", study.LAST)
    hours = pd.date_range("2021-11-10", "2025-10-20", freq="h", tz="UTC")
    world = pd.Series(np.exp(rng.normal(0, 0.001, len(hours)).cumsum()), hours)
    night = study.nights(pd.Series(1.0, days), world).night.reindex(days, fill_value=0)
    return np.exp((link * night + rng.normal(0, 0.008, len(days))).cumsum()), world


@pytest.mark.parametrize("link, passes", [(1, True), (0, False)])
def test_a_planted_link_passes_and_no_link_does_not(link, passes):
    gold, world = made(link)
    assert study.study(gold, world)["passes"] is passes
    assert not study.study(study.shuffled(gold), world)["passes"]


def test_only_the_night_hours_count():
    gold, world = made(1)
    hour = world.index.tz_convert(study.ZONE).hour
    only_night = world.where((hour < 8) | (hour > 20), 5)
    pd.testing.assert_frame_equal(study.nights(gold, world), study.nights(gold, only_night))


@pytest.mark.parametrize("day, evening, morning", [
    ("2022-07-05", "2022-07-04T17:00Z", "2022-07-05T03:00Z"),
    ("2023-07-05", "2023-07-04T18:00Z", "2023-07-05T04:00Z"),
])
def test_the_hours_are_local_also_in_past_summers(day, evening, morning):
    gold, world = made(1)
    row = study.nights(gold, world).loc[day]
    assert (row.evening, row.morning) == (world[pd.Timestamp(evening)], world[pd.Timestamp(morning)])
    assert row.move == pytest.approx(np.log(gold[pd.Timestamp(day)] / gold[pd.Timestamp(day) - study.DAY]))


def test_missing_days_and_halved_prices_are_left_out():
    gold, world = made(1)
    broken = gold.drop(pd.Timestamp("2024-06-26"))
    broken[pd.Timestamp("2023-10-03")] /= 2
    left_out = study.nights(gold, world).index.difference(study.nights(broken, world).index)
    assert left_out.strftime("%Y-%m-%d").tolist() == ["2023-10-03", "2023-10-04", "2024-06-26", "2024-06-27"]


def test_an_old_world_price_is_not_used():
    gold, world = made(1)
    holed = world.drop(world["2024-01-10T00:00Z":"2024-01-10T06:00Z"].index)
    assert pd.Timestamp("2024-01-10") not in study.nights(gold, holed).index
