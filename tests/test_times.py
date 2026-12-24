from datetime import datetime, timedelta

import pytest

import times


def test_tehran_is_three_and_a_half_hours_ahead_all_year():
    for month in (1, 7):
        assert datetime(2026, month, 1, tzinfo=times.TEHRAN).utcoffset() == timedelta(hours=3, minutes=30)


def test_iso_writes_any_time_zone_as_utc_seconds():
    assert times.iso(datetime(2026, 11, 14, 2, 15, 9, 987654, tzinfo=times.TEHRAN)) == "2026-11-13T22:45:09Z"


@pytest.mark.parametrize("text,offset", [
    ("2026-01-02T03:04:05Z", timedelta(0)),
    ("2026-01-02T03:04:05+03:30", timedelta(hours=3, minutes=30)),
    ("2026-01-02T03:04:05", None),
])
def test_parsed_keeps_the_zone_it_reads(text, offset):
    found = times.parsed(text)
    assert found.replace(tzinfo=None) == datetime(2026, 1, 2, 3, 4, 5)
    assert found.utcoffset() == offset


def test_a_day_with_a_zone_and_no_time_has_no_zone():
    assert times.parsed("2026-01-02Z") == datetime(2026, 1, 2)


@pytest.mark.parametrize("text", ["", "later", " 2026-01-02T03:04:05Z", "2026-01-02T03:04:05Z "])
def test_parsed_refuses_what_is_not_a_time(text):
    with pytest.raises(ValueError):
        times.parsed(text)
