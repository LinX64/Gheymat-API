import datetime
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))

import cadence as c

TEHRAN = datetime.timezone(datetime.timedelta(hours=3, minutes=30))
DATES = {
    "saturday": datetime.date(2026, 11, 14),
    "sunday": datetime.date(2026, 11, 15),
    "monday": datetime.date(2026, 11, 16),
    "tuesday": datetime.date(2026, 11, 17),
    "wednesday": datetime.date(2026, 11, 18),
    "thursday": datetime.date(2026, 11, 19),
    "friday": datetime.date(2026, 11, 20),
}
WEEKDAY_NUMBERS = {
    "saturday": 5, "sunday": 6, "monday": 0, "tuesday": 1,
    "wednesday": 2, "thursday": 3, "friday": 4,
}
SAT_TO_WED = ["saturday", "sunday", "monday", "tuesday", "wednesday"]
SAT_WED_EDGES = [
    ("06:59", c.NIGHT),
    ("07:00", c.MID),
    ("08:59", c.MID),
    ("09:00", c.PEAK),
    ("18:59", c.PEAK),
    ("19:00", c.MID),
    ("22:59", c.MID),
    ("23:00", c.NIGHT),
    ("00:00", c.NIGHT),
]
THURSDAY_EDGES = [
    ("06:59", c.NIGHT),
    ("07:00", c.MID),
    ("09:00", c.PEAK),
    ("12:59", c.PEAK),
    ("13:00", c.MID),
    ("22:59", c.MID),
    ("23:00", c.NIGHT),
]


def at(weekday_name, hhmm):
    hour, minute = (int(part) for part in hhmm.split(":"))
    day = DATES[weekday_name.lower()]
    local = datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=TEHRAN)
    return int(local.timestamp())


def test_helper_weekdays_match_names():
    for name, number in WEEKDAY_NUMBERS.items():
        assert DATES[name].weekday() == number, name


def test_helper_is_tehran_local():
    assert at("saturday", "00:00") == int(
        datetime.datetime(2026, 11, 13, 20, 30, tzinfo=datetime.UTC).timestamp()
    )


@pytest.mark.parametrize("day", SAT_TO_WED)
@pytest.mark.parametrize("hhmm,expected", SAT_WED_EDGES)
def test_saturday_to_wednesday_edges(day, hhmm, expected):
    assert c.tier(at(day, hhmm)) == expected


@pytest.mark.parametrize("hhmm,expected", THURSDAY_EDGES)
def test_thursday_edges(hhmm, expected):
    assert c.tier(at("thursday", hhmm)) == expected


@pytest.mark.parametrize("hour", range(24))
def test_friday_is_night_all_day(hour):
    assert c.tier(at("friday", f"{hour:02d}:00")) == c.NIGHT


def test_saturday_early_morning_continues_friday_night():
    assert c.tier(at("saturday", "00:00")) == c.NIGHT
    assert c.tier(at("saturday", "06:59")) == c.NIGHT


def test_tier_seconds_by_tier():
    assert c.tier_seconds("peak", 90) == 90
    assert c.tier_seconds("mid", 90) == 180
    assert c.tier_seconds("night", 90) == 300


def test_night_seconds_below_stale_rule():
    assert c.NIGHT_SECONDS < 900


def test_poll_seconds_by_tier():
    assert c.poll_seconds("peak") == 15
    assert c.poll_seconds("mid") == 30
    assert c.poll_seconds("night") == 60


def test_poll_seconds_unknown_falls_back_to_peak():
    assert c.poll_seconds("unknown") == 15


def test_local_time_offset_is_plus_three_thirty():
    utc_zero = datetime.datetime.fromtimestamp(0, datetime.UTC)
    local = c.local_time(0)
    assert local - utc_zero == datetime.timedelta(hours=3, minutes=30)
    assert (local.hour, local.minute) == (3, 30)


@pytest.mark.parametrize("name", SAT_TO_WED + ["thursday", "friday"])
@pytest.mark.parametrize("hhmm", ["00:00", "07:00", "09:00", "13:00", "19:00", "23:00"])
def test_tier_same_for_int_and_float_epochs(name, hhmm):
    epoch = at(name, hhmm)
    assert c.tier(epoch) == c.tier(float(epoch))


def epoch(day, clock):
    hour, minute = (int(part) for part in clock.split(":"))
    local = datetime.datetime.combine(DATES[day], datetime.time(hour, minute), TEHRAN)
    return int(local.timestamp())


@pytest.mark.parametrize("day", SAT_TO_WED)
@pytest.mark.parametrize("clock,expected", [
    ("07:59", False), ("08:00", True), ("12:30", True), ("16:59", True), ("17:00", False), ("23:00", False),
])
def test_window_open_saturday_to_wednesday(day, clock, expected):
    assert c.in_window(epoch(day, clock)) is expected


@pytest.mark.parametrize("clock,expected", [
    ("07:59", False), ("08:00", True), ("12:59", True), ("13:00", False), ("16:59", False),
])
def test_window_thursday_closes_at_13(clock, expected):
    assert c.in_window(epoch("thursday", clock)) is expected


@pytest.mark.parametrize("clock", ["08:00", "10:00", "16:59", "19:00", "23:00"])
def test_window_closed_friday(clock):
    assert c.in_window(epoch("friday", clock)) is False


@pytest.mark.parametrize("day", SAT_TO_WED + ["thursday", "friday"])
@pytest.mark.parametrize("clock,expected", [
    ("20:29", False), ("20:30", True), ("20:34", True), ("20:35", False),
    ("23:29", False), ("23:30", True), ("23:34", True), ("23:35", False),
    ("02:59", False), ("03:00", True), ("03:04", True), ("03:05", False),
    ("05:59", False), ("06:00", True), ("06:04", True), ("06:05", False),
    ("18:29", False), ("18:30", True), ("18:34", True), ("18:35", False),
    ("21:59", False), ("22:00", True), ("22:04", True), ("22:05", False),
    ("01:00", False), ("02:00", False), ("19:30", False),
])
def test_night_slots_open_every_day(day, clock, expected):
    assert c.in_window(epoch(day, clock)) is expected


def test_night_slot_is_not_day_window():
    assert c.in_night_slot(epoch("friday", "20:30")) is True
    assert c.in_day_window(epoch("friday", "20:30")) is False
    assert c.in_day_window(epoch("saturday", "10:00")) is True
    assert c.in_night_slot(epoch("saturday", "10:00")) is False


def test_next_day_open_ignores_night_slots():
    evening = epoch("saturday", "20:00")
    assert c.next_day_open(evening) == epoch("sunday", "08:00")


def test_next_night_start():
    assert c.next_night_start(epoch("friday", "13:00")) == epoch("friday", "15:00")
    assert c.next_night_start(epoch("friday", "20:30")) == epoch("friday", "22:00")
    assert c.next_night_start(epoch("friday", "23:40")) == epoch("friday", "03:00") + 86400


def test_night_slot_tier_is_night_or_mid_as_before():
    assert c.tier(epoch("friday", "20:30")) == c.NIGHT
    assert c.tier(epoch("saturday", "23:30")) == c.NIGHT


@pytest.mark.parametrize("day", SAT_TO_WED + ["thursday"])
@pytest.mark.parametrize("clock", ["09:00", "12:00", "15:00"])
def test_friday_slots_are_friday_only(day, clock):
    assert c.in_night_slot(epoch(day, clock)) is False
    assert c.in_night_slot(epoch("friday", clock)) is True


@pytest.mark.parametrize("clock,expected", [
    ("11:59", False), ("12:00", True), ("12:04", True), ("12:05", False),
])
def test_friday_noon_slot_edges(clock, expected):
    assert c.in_window(epoch("friday", clock)) is expected
    assert c.in_night_slot(epoch("friday", clock)) is expected


def test_friday_noon_slot_has_night_slot_length():
    assert c.FRIDAY_SLOTS == ((9, 0), (12, 0), (15, 0))
    start = epoch("friday", "12:00")
    assert c.in_night_slot(start + c.NIGHT_SLOT_MINUTES * 60 - 1) is True
    assert c.in_night_slot(start + c.NIGHT_SLOT_MINUTES * 60) is False


def test_next_night_start_includes_friday_noon():
    assert c.next_night_start(epoch("friday", "08:00")) == epoch("friday", "09:00")
    assert c.next_night_start(epoch("friday", "12:00")) == epoch("friday", "15:00")
    assert c.next_night_start(epoch("thursday", "23:40")) == epoch("friday", "03:00")
    assert c.next_night_start(epoch("saturday", "10:00")) == epoch("saturday", "18:30")


def test_saturday_evening_slot_is_mid_tier():
    assert c.tier(epoch("saturday", "20:30")) == c.MID
