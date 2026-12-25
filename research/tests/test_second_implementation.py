import math
import sys
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import reopening as study

SEEDS = (4, 9, 16, 25, 36, 49)
SEED_OF_THE_SEPARATE_HISTORIES = 64
FEW_DRAWS = 200

FIRST_REOPENING = date(2020, 10, 24)
LAST_REOPENING = date(2025, 10, 19)
TETHER_WEIGHT = 0.5
LARGEST_MOVE = 0.25
EARLIER_REOPENINGS_NEEDED = 20
REOPENINGS_NEEDED = 120
SHARE_WITH_A_TETHER_MOVE_NEEDED = 0.8
FRIDAY = 4
SATURDAY = 5
ONE_DAY = timedelta(days=1)
CURRENCIES = ("usd", "eur")

PARTS_AGAINST_NO_CHANGE = ("whole", "any change opens", "after every friday", "first half", "second half")
PART_AGAINST_THE_AVERAGE_MOVE = "against the average move"

A_COIN_CHANGED = "open when a coin changed"
ANYTHING_CHANGED = "open when a coin or a currency changed"
EVERY_SATURDAY = "open when a coin changed and on every saturday"

UNKNOWN_DATE = "a date between that is not a friday has no close of any coin"
NO_CLOSE_ON_LAST_OPEN_DAY = "no close on the last open day"
NO_CLOSE_ON_REOPENING = "no close on the reopening"
NO_TETHER_VALUE = "no tether value on the start or on the day before the reopening"
TETHER_ROSE_BEYOND_LIMIT = "tether rose beyond 25%"
TETHER_FELL_BEYOND_LIMIT = "tether fell beyond 25%"
OWN_RISE_BEYOND_LIMIT = "own rise beyond 25%"
OWN_FALL_BEYOND_LIMIT = "own fall beyond 25%"
REASONS = {
    UNKNOWN_DATE,
    NO_CLOSE_ON_LAST_OPEN_DAY,
    NO_CLOSE_ON_REOPENING,
    NO_TETHER_VALUE,
    TETHER_ROSE_BEYOND_LIMIT,
    TETHER_FELL_BEYOND_LIMIT,
    OWN_RISE_BEYOND_LIMIT,
    OWN_FALL_BEYOND_LIMIT,
}

HISTORY_DAYS = ("2020-10-01", "2025-11-30")
QUIET = {"coins": "same", "currencies": "same"}
NO_CLOSES = {"coins": "none", "currencies": "none"}
THURSDAY_BEFORE_THE_FIRST_REOPENING = FIRST_REOPENING - timedelta(days=2)
THURSDAY_BEFORE_THE_LAST_REOPENING = LAST_REOPENING - timedelta(days=3)
FIXED_WEEKS = {
    THURSDAY_BEFORE_THE_FIRST_REOPENING - timedelta(days=7): {5: QUIET},
    THURSDAY_BEFORE_THE_FIRST_REOPENING: {},
    THURSDAY_BEFORE_THE_LAST_REOPENING: {2: QUIET, 4: QUIET},
}
PLANTED_DAYS_AROUND_A_THURSDAY = range(-1, 13)
FIRST_FORTNIGHT = THURSDAY_BEFORE_THE_FIRST_REOPENING + timedelta(days=13)
FORTNIGHTS = (THURSDAY_BEFORE_THE_LAST_REOPENING - ONE_DAY - FIRST_FORTNIGHT).days // 14
PLANTED_WEEKS = {
    "a coin changes on the friday": {1: {"one coin": "move"}},
    "a coin changes on the friday before a quiet saturday": {1: {"one coin": "move"}, 2: QUIET},
    "a coin without a close on the thursday changes on the friday": {0: {"one coin": "none"}, 1: {"one coin": "move"}},
    "a coin changes on a friday without tether before a quiet saturday": {
        1: {"one coin": "move", "tether": "hidden"},
        2: QUIET,
    },
    "a coin without a close on the friday keeps its price on a quiet saturday": {1: {"one coin": "none"}, 2: QUIET},
    "a coin changes on both fridays of a long closure": {
        1: {"one coin": "move"},
        **dict.fromkeys(range(2, 8), QUIET),
        8: {"one coin": "move"},
        9: QUIET,
    },
    "a coin rises beyond the limit on the reopening": {2: {"one coin": "rise"}},
    "a coin falls beyond the limit on the reopening": {2: {"one coin": "fall"}},
    "a coin falls beyond the limit on the friday": {1: {"one coin": "fall"}},
    "a coin rises beyond the limit on the thursday": {0: {"one coin": "rise"}},
    "a coin has no close on the reopening": {2: {"one coin": "none"}},
    "a coin does not change on the reopening": {2: {"one coin": "same"}},
    "tether rises beyond the limit on the friday": {1: {"tether": "rise"}},
    "tether falls beyond the limit on the friday": {1: {"tether": "fall"}},
    "tether falls beyond the limit on the thursday": {0: {"tether": "fall"}},
    "tether rises beyond the limit on the reopening": {2: {"tether": "rise"}},
    "no tether on the thursday": {0: {"tether": "hidden"}},
    "no tether on the friday": {1: {"tether": "hidden"}},
    "no close at all on the friday": {1: NO_CLOSES},
    "no close at all on the saturday": {2: NO_CLOSES},
    "no close at all on the monday": {4: NO_CLOSES},
    "only the dollar changes on a quiet monday": {4: {**QUIET, "usd": "move"}},
    "only the euro changes on the sunday of three quiet days": {2: QUIET, 3: {**QUIET, "eur": "move"}, 4: QUIET},
    "a quiet thursday": {0: QUIET},
    "two quiet days": {2: QUIET, 3: QUIET},
    "four quiet days": {2: QUIET, 3: QUIET, 4: QUIET, 5: QUIET},
}
PLANTED_DAYS_SINCE_THE_LAST_OPEN_DAY = {2, 3, 4, 5, 6, 10}
SPARE_WEEK = {}
SPARE_WEEK_WITHOUT_TETHER = {0: {"tether": "hidden"}}
NO_TETHER_ON_THE_LAST_OPEN_DAY = "a coin that changed on the friday counts without a tether value on the last open day"
TETHER_JUMP_SINCE_THE_LAST_OPEN_DAY = "a coin that changed on the friday of a tether jump counts"
CLOSES_OF_CURRENCIES_ONLY = "a closed day with closes of currencies only leaves the reopening out"
WEEK_OF_AN_OPEN_POINT = {
    NO_TETHER_ON_THE_LAST_OPEN_DAY: {0: {"tether": "hidden"}, 1: {"one coin": "move"}},
    TETHER_JUMP_SINCE_THE_LAST_OPEN_DAY: {1: {"one coin": "move", "tether": "rise"}},
    CLOSES_OF_CURRENCIES_ONLY: {2: {"coins": "none", "currencies": "same"}},
}
COIN_CHANCES = {
    "open": {"move": 0.86, "same": 0.09},
    "holiday": {"move": 0.0, "same": 0.85},
    "friday": {"move": 0.06, "same": 0.75},
    "friday without a change": {"move": 0.0, "same": 0.81},
}
CURRENCY_CHANCES = {
    "open": {"move": 0.9, "same": 0.07},
    "holiday": {"move": 0.25, "same": 0.65},
    "friday": {"move": 0.15, "same": 0.7},
    "friday without a change": {"move": 0.15, "same": 0.7},
}
CHANCE_THAT_A_HOLIDAY_STARTS = 0.03
LONGEST_HOLIDAY = 4
CHANCE_OF_NO_CLOSE_AT_ALL = 0.01
CHANCE_OF_NO_TETHER = 0.07
STRETCHES_WITHOUT_TETHER = 2
SHORTEST_STRETCH_IN_FORTNIGHTS = 3
LONGEST_STRETCH_IN_FORTNIGHTS = 7
DAYS_OF_A_LONG_STRETCH = 30
LOWEST_FIRST_PRICE = 20_000_000.0
FIRST_TETHER = 30_000.0
STRONGEST_LINK = 1.5
USUAL_MARKET_STEP = 0.006
LARGEST_MARKET_STEP = 0.015
USUAL_STEP_OF_ITS_OWN = 0.008
SMALLEST_STEP = 0.002
LARGEST_STEP = 0.1
USUAL_TETHER_NOISE = 0.002
LARGEST_TETHER_NOISE = 0.005
SMALLEST_JUMP = 0.4
LARGEST_JUMP = 0.46
JUMPS = ("rise", "fall")
CHANGES = ("move", *JUMPS)


def values_by_date(column):
    return {stamp.date(): float(value) for stamp, value in column.items() if not math.isnan(value)}


def days_of_change(prices):
    return {day for earlier, day in pairwise(sorted(prices)) if prices[day] != prices[earlier]}


def history_of(calendar, prices, tether):
    return {
        "calendar": calendar,
        "prices": prices,
        "changed": {name: days_of_change(column) for name, column in prices.items()},
        "tether": tether,
    }


def history_from(closes, tether):
    prices = {name: values_by_date(closes[name]) for name in closes.columns}
    return history_of([stamp.date() for stamp in closes.index], prices, values_by_date(tether))


def open_days(history, watched, every_saturday=False):
    changed = [history["changed"][name] for name in watched]
    return [
        day
        for day in history["calendar"]
        if day.weekday() != FRIDAY
        and ((every_saturday and day.weekday() == SATURDAY) or any(day in days for days in changed))
    ]


def days_between(earlier, later):
    return [earlier + timedelta(days=count) for count in range(1, (later - earlier).days)]


def nobody_can_tell(history, closed):
    return any(
        day.weekday() != FRIDAY and not any(day in history["prices"][coin] for coin in study.COINS) for day in closed
    )


def start_of(history, coin, last_open, reopening):
    changed = history["changed"][coin]
    return max((day for day in days_between(last_open, reopening) if day in changed), default=last_open)


def reason_left_out(history, coin, last_open, reopening):
    prices = history["prices"][coin]
    tether = history["tether"]
    start = start_of(history, coin, last_open, reopening)
    day_before = reopening - ONE_DAY
    if last_open not in prices:
        return NO_CLOSE_ON_LAST_OPEN_DAY
    if reopening not in prices:
        return NO_CLOSE_ON_REOPENING
    if start not in tether or day_before not in tether:
        return NO_TETHER_VALUE
    tether_move = math.log(tether[day_before] / tether[start])
    if abs(tether_move) > LARGEST_MOVE:
        return TETHER_ROSE_BEYOND_LIMIT if tether_move > 0 else TETHER_FELL_BEYOND_LIMIT
    own_move = prices[reopening] / prices[start] - 1
    if abs(own_move) > LARGEST_MOVE:
        return OWN_RISE_BEYOND_LIMIT if own_move > 0 else OWN_FALL_BEYOND_LIMIT
    return None


def coin_at(history, coin, last_open, reopening):
    prices = history["prices"][coin]
    tether = history["tether"]
    start = start_of(history, coin, last_open, reopening)
    return {
        "start": start,
        "last price": prices[start],
        "close": prices[reopening],
        "tether move": math.log(tether[reopening - ONE_DAY] / tether[start]),
    }


def reopenings(history, opened, first=FIRST_REOPENING, last=LAST_REOPENING):
    used = []
    left_out = []
    for last_open, reopening in pairwise(opened):
        if (reopening - last_open).days < 2 or not first <= reopening <= last:
            continue
        if nobody_can_tell(history, days_between(last_open, reopening)):
            left_out.append(UNKNOWN_DATE)
            continue
        reasons = {coin: reason_left_out(history, coin, last_open, reopening) for coin in study.COINS}
        left_out.extend(reason for reason in reasons.values() if reason)
        coins = {coin: coin_at(history, coin, last_open, reopening) for coin, reason in reasons.items() if not reason}
        if coins:
            used.append({"reopening": reopening, "last open": last_open, "coins": coins})
    return {"used": used, "left out": left_out}


def mean(numbers):
    return sum(numbers) / len(numbers)


def error_of_forecast(coin):
    forecast = coin["last price"] * math.exp(TETHER_WEIGHT * coin["tether move"])
    return abs(math.log(forecast / coin["close"]))


def error_of_move(coin, move):
    return abs(math.log(coin["last price"] * move / coin["close"]))


def score(used, moves):
    forecast = sum(mean([error_of_forecast(coin) for coin in day["coins"].values()]) for day in used)
    other = sum(mean([error_of_move(coin, move) for coin in day["coins"].values()]) for day, move in zip(used, moves))
    return {"days": len(used), "gain": 1 - forecast / other}


def against_no_change(used):
    return score(used, [1.0] * len(used))


def average_moves_before(used):
    averages = []
    moves = []
    for day in used:
        averages.append(math.exp(mean(moves)) if len(moves) >= EARLIER_REOPENINGS_NEEDED else 1.0)
        moves.append(mean([math.log(coin["close"] / coin["last price"]) for coin in day["coins"].values()]))
    return averages


def readings_of(history):
    coins = list(study.COINS)
    return {
        A_COIN_CHANGED: reopenings(history, open_days(history, coins)),
        ANYTHING_CHANGED: reopenings(history, open_days(history, [*coins, *CURRENCIES])),
        EVERY_SATURDAY: reopenings(history, open_days(history, coins, every_saturday=True)),
    }


def six_parts(readings):
    whole = readings[A_COIN_CHANGED]["used"]
    middle = len(whole) // 2
    return {
        "whole": against_no_change(whole),
        PART_AGAINST_THE_AVERAGE_MOVE: score(whole, average_moves_before(whole)),
        "any change opens": against_no_change(readings[ANYTHING_CHANGED]["used"]),
        "after every friday": against_no_change(readings[EVERY_SATURDAY]["used"]),
        "first half": against_no_change(whole[:middle]),
        "second half": against_no_change(whole[middle:]),
    }


def parts_of_both(closes, tether):
    own = six_parts(readings_of(history_from(closes, tether)))
    return study.study(closes, tether)["parts"], own


def differences(found, own, names):
    studied = {name: (int(found[name]["days"]), float(found[name]["gain"])) for name in names}
    second = {name: (own[name]["days"], own[name]["gain"]) for name in names}
    return {
        name: {"study": studied[name], "second": second[name]}
        for name in names
        if studied[name][0] != second[name][0] or studied[name][1] != pytest.approx(second[name][1], rel=1e-9)
    }


def days_of_fortnight(number):
    start = FIRST_FORTNIGHT + timedelta(days=14 * number)
    return [start + timedelta(days=count) for count in range(14)]


def planted_recipe(day, changes, one_coin):
    usual = "same" if day.weekday() == FRIDAY else "move"
    recipe = dict.fromkeys([*study.COINS, *CURRENCIES], usual) | {"tether": "move"}
    groups = {"coins": study.COINS, "currencies": CURRENCIES, "one coin": [one_coin]}
    for group, action in changes.items():
        recipe |= dict.fromkeys(groups.get(group, [group]), action)
    return recipe


def planted_days(rng, thursday, changes):
    one_coin = study.COINS[int(rng.integers(0, len(study.COINS)))]
    days = {offset: thursday + timedelta(days=offset) for offset in PLANTED_DAYS_AROUND_A_THURSDAY}
    return {day: planted_recipe(day, changes.get(offset, {}), one_coin) for offset, day in days.items()}


def random_holidays(rng, calendar):
    holidays = set()
    days_left = 0
    for day in calendar:
        if days_left == 0 and rng.random() < CHANCE_THAT_A_HOLIDAY_STARTS:
            days_left = int(rng.integers(1, LONGEST_HOLIDAY + 1))
        if days_left > 0:
            holidays.add(day)
            days_left -= 1
    return holidays


def made_up_plan(rng, calendar, more_weeks):
    without_tether = set()
    for _ in range(STRETCHES_WITHOUT_TETHER):
        first = int(rng.integers(LONGEST_STRETCH_IN_FORTNIGHTS, FORTNIGHTS - LONGEST_STRETCH_IN_FORTNIGHTS))
        length = int(rng.integers(SHORTEST_STRETCH_IN_FORTNIGHTS, LONGEST_STRETCH_IN_FORTNIGHTS + 1))
        without_tether.update(range(first, first + length))
    free = [number for number in range(FORTNIGHTS) if number not in without_tether]
    weeks = dict(FIXED_WEEKS)
    for changes in [*PLANTED_WEEKS.values(), *more_weeks]:
        number = free.pop(int(rng.integers(0, len(free))))
        weeks[days_of_fortnight(number)[1]] = changes
    planted = {}
    for thursday, changes in weeks.items():
        planted |= planted_days(rng, thursday, changes)
    return {
        "planted": planted,
        "without tether": {day for number in without_tether for day in days_of_fortnight(number)},
        "holidays": random_holidays(rng, calendar),
    }


def kind_of(day, plan, friday_changes_allowed):
    if day.weekday() != FRIDAY:
        return "holiday" if day in plan["holidays"] else "open"
    return "friday" if friday_changes_allowed else "friday without a change"


def one_of(rng, chances):
    draw = rng.random()
    if draw < chances["move"]:
        return "move"
    return "same" if draw < chances["move"] + chances["same"] else "none"


def random_recipe(rng, day, plan, friday_changes_allowed):
    kind = kind_of(day, plan, friday_changes_allowed)
    recipe = {coin: one_of(rng, COIN_CHANCES[kind]) for coin in study.COINS}
    no_coin_has_a_close = all(action == "none" for action in recipe.values())
    recipe |= {currency: one_of(rng, CURRENCY_CHANCES[kind]) for currency in CURRENCIES}
    if rng.random() < CHANCE_OF_NO_CLOSE_AT_ALL or no_coin_has_a_close:
        recipe = dict.fromkeys(recipe, "none")
    hidden = day in plan["without tether"] or rng.random() < CHANCE_OF_NO_TETHER
    recipe["tether"] = "hidden" if hidden else "move"
    return recipe


def within(bound, number):
    return max(-bound, min(bound, number))


def step_beyond_the_limit(rng, action):
    size = SMALLEST_JUMP + (LARGEST_JUMP - SMALLEST_JUMP) * rng.random()
    return size if action == "rise" else -size


def starting_state(rng):
    names = [*study.COINS, *CURRENCIES]
    return {
        "market": 0.0,
        "tether shift": 0.0,
        "level": {name: LOWEST_FIRST_PRICE * (1.0 + rng.random()) for name in names},
        "seen": dict.fromkeys(names, 0.0),
        "link": dict.fromkeys(study.COINS, STRONGEST_LINK * rng.random()) | dict.fromkeys(CURRENCIES, 1.0),
    }


def next_close(rng, state, name, action):
    if action == "none":
        return math.nan
    if action != "same":
        drift = state["link"][name] * (state["market"] - state["seen"][name])
        wanted = within(LARGEST_STEP, drift + float(rng.normal(0.0, USUAL_STEP_OF_ITS_OWN)))
        ordinary = math.copysign(max(abs(wanted), SMALLEST_STEP), wanted)
        step = step_beyond_the_limit(rng, action) if action in JUMPS else ordinary
        state["level"][name] *= math.exp(step)
        state["seen"][name] = state["market"]
    return state["level"][name]


def next_tether(rng, state, action):
    noise = within(LARGEST_TETHER_NOISE, float(rng.normal(0.0, USUAL_TETHER_NOISE)))
    if action in JUMPS:
        state["tether shift"] += step_beyond_the_limit(rng, action)
    if action == "hidden":
        return math.nan
    return FIRST_TETHER * math.exp(state["market"] + state["tether shift"] + noise)


def next_row(rng, state, recipe):
    state["market"] += within(LARGEST_MARKET_STEP, float(rng.normal(0.0, USUAL_MARKET_STEP)))
    row = {name: next_close(rng, state, name, recipe[name]) for name in state["level"]}
    return row | {"tether": next_tether(rng, state, recipe["tether"])}


def made_up_rows(rng, calendar, plan):
    state = starting_state(rng)
    rows = []
    tether_since_last_open_day = True
    for day in calendar:
        recipe = plan["planted"].get(day) or random_recipe(rng, day, plan, tether_since_last_open_day)
        rows.append(next_row(rng, state, recipe))
        opened = day.weekday() != FRIDAY and any(recipe[coin] in CHANGES for coin in study.COINS)
        tether_since_last_open_day = recipe["tether"] != "hidden" and (opened or tether_since_last_open_day)
    return rows


def one_history(seed, more_weeks):
    rng = np.random.default_rng(seed)
    index = pd.date_range(*HISTORY_DAYS, freq="D")
    calendar = [stamp.date() for stamp in index]
    rows = made_up_rows(rng, calendar, made_up_plan(rng, calendar, more_weeks))
    closes = pd.DataFrame({name: [row[name] for row in rows] for name in [*study.COINS, *CURRENCIES]}, index=index)
    kept = [
        place
        for place, (day, row) in enumerate(zip(calendar, rows))
        if not (math.isnan(row["tether"]) and day.toordinal() % 2)
    ]
    return closes, pd.Series([row["tether"] for row in rows], index=index).iloc[kept]


def made_up_history(seed):
    closes, tether = one_history(seed, [SPARE_WEEK])
    history = history_from(closes, tether)
    if len(reopenings(history, open_days(history, study.COINS))["used"]) % 2 == seed % 2:
        return closes, tether
    return one_history(seed, [SPARE_WEEK_WITHOUT_TETHER])


def plain_weeks(weeks, friday_tether, friday_move, saturday_move):
    calendar = [FIRST_REOPENING + timedelta(days=count) for count in range(-3, 7 * weeks - 3)]
    moves = {FRIDAY: friday_move, SATURDAY: saturday_move}
    price = 1000.0
    prices = {}
    for day in calendar:
        price *= moves.get(day.weekday(), 1.01)
        prices[day] = price
    tether = {day: 30_000.0 * (friday_tether if day.weekday() == FRIDAY else 1.0) for day in calendar}
    steady = dict.fromkeys(calendar, 1.0)
    return history_of(calendar, dict.fromkeys(study.COINS, prices) | dict.fromkeys(CURRENCIES, steady), tether)


def days_of(parts):
    return {name: part["days"] for name, part in parts.items()}


def gains_of(parts):
    return {name: part["gain"] for name, part in parts.items()}


def tether_moved_beyond_the_limit_since_the_last_open_day(history, day):
    tether = history["tether"]
    return abs(math.log(tether[day["reopening"] - ONE_DAY] / tether[day["last open"]])) > LARGEST_MOVE


def has_closes_of_currencies_only(history, day):
    prices = history["prices"]
    return not any(day in prices[coin] for coin in study.COINS) and any(day in prices[name] for name in CURRENCIES)


def open_points_met(history):
    used = [day for reading in readings_of(history).values() for day in reading["used"]]
    with_tether = [day for day in used if day["last open"] in history["tether"]]
    met = {
        NO_TETHER_ON_THE_LAST_OPEN_DAY: len(with_tether) < len(used),
        TETHER_JUMP_SINCE_THE_LAST_OPEN_DAY: any(
            tether_moved_beyond_the_limit_since_the_last_open_day(history, day) for day in with_tether
        ),
        CLOSES_OF_CURRENCIES_ONLY: any(has_closes_of_currencies_only(history, day) for day in history["calendar"]),
    }
    return {name for name, found in met.items() if found}


def longest_stretch_without(values, calendar):
    longest = 0
    running = 0
    for day in calendar:
        running = 0 if day in values else running + 1
        longest = max(longest, running)
    return longest


def test_study_scores_the_days_and_coins_of_the_rules():
    assert pd.Timestamp(study.FIRST).date() == FIRST_REOPENING
    assert pd.Timestamp(study.LAST).date() == LAST_REOPENING
    assert len(set(study.COINS)) == 5
    assert not set(study.COINS) & {*CURRENCIES, "tether"}


def test_second_implementation_halves_the_error_when_coins_follow_the_friday_move_of_tether():
    parts = six_parts(readings_of(plain_weeks(31, friday_tether=1.02, friday_move=1.0, saturday_move=1.02)))
    assert days_of(parts) == dict.fromkeys(parts, 31) | {"first half": 15, "second half": 16}
    assert gains_of(parts) == pytest.approx(
        dict.fromkeys(PARTS_AGAINST_NO_CHANGE, 0.5) | {PART_AGAINST_THE_AVERAGE_MOVE: 1 - (31 * 0.5) / 20}
    )


def test_second_implementation_forecasts_no_change_for_coins_that_changed_on_the_friday():
    parts = six_parts(readings_of(plain_weeks(31, friday_tether=1.02, friday_move=1.01, saturday_move=1.02)))
    assert days_of(parts) == dict.fromkeys(parts, 31) | {"first half": 15, "second half": 16}
    assert gains_of(parts) == pytest.approx(
        dict.fromkeys(PARTS_AGAINST_NO_CHANGE, 0.0) | {PART_AGAINST_THE_AVERAGE_MOVE: 1 - 31 / 20}
    )


@pytest.mark.parametrize("seed", SEEDS)
def test_study_agrees_with_the_second_implementation(seed, monkeypatch):
    monkeypatch.setattr(study, "DRAWS", FEW_DRAWS)
    found, own = parts_of_both(*made_up_history(seed))
    assert differences(found, own, PARTS_AGAINST_NO_CHANGE) == {}


@pytest.mark.parametrize("seed", SEEDS)
def test_study_takes_the_average_move_as_the_mean_log_move_of_the_earlier_reopenings(seed, monkeypatch):
    monkeypatch.setattr(study, "DRAWS", FEW_DRAWS)
    found, own = parts_of_both(*made_up_history(seed))
    assert differences(found, own, [PART_AGAINST_THE_AVERAGE_MOVE]) == {}


@pytest.mark.parametrize("point", list(WEEK_OF_AN_OPEN_POINT))
def test_study_agrees_on_a_point_that_the_rules_leave_open(point, monkeypatch):
    monkeypatch.setattr(study, "DRAWS", FEW_DRAWS)
    closes, tether = one_history(SEED_OF_THE_SEPARATE_HISTORIES, [WEEK_OF_AN_OPEN_POINT[point]])
    assert open_points_met(history_from(closes, tether)) == {point}
    found, own = parts_of_both(closes, tether)
    assert differences(found, own, PARTS_AGAINST_NO_CHANGE) == {}


@pytest.mark.parametrize("seed", SEEDS)
def test_made_up_history_meets_no_point_that_the_rules_leave_open(seed):
    assert open_points_met(history_from(*made_up_history(seed))) == set()


@pytest.mark.parametrize("seed", SEEDS)
def test_made_up_history_has_enough_reopenings_and_some_on_both_sides_of_the_studied_days(seed):
    history = history_from(*made_up_history(seed))
    opened = open_days(history, study.COINS)
    whole = reopenings(history, opened)["used"]
    everything = reopenings(history, opened, date.min, date.max)["used"]
    with_a_tether_move = [day for day in whole if any(coin["tether move"] != 0 for coin in day["coins"].values())]
    assert len(whole) % 2 == seed % 2
    assert len(whole) >= REOPENINGS_NEEDED
    assert len(with_a_tether_move) >= SHARE_WITH_A_TETHER_MOVE_NEEDED * len(whole)
    assert whole[0]["reopening"] == FIRST_REOPENING
    assert whole[-1]["reopening"] == LAST_REOPENING
    assert everything[0]["reopening"] < FIRST_REOPENING
    assert everything[-1]["reopening"] > LAST_REOPENING


@pytest.mark.parametrize("seed", SEEDS)
def test_made_up_history_holds_every_kind_of_closure_and_of_coin(seed):
    readings = readings_of(history_from(*made_up_history(seed)))
    whole = readings[A_COIN_CHANGED]["used"]
    coins = [(day, coin) for day in whole for coin in day["coins"].values()]
    assert {(day["reopening"] - day["last open"]).days for day in whole} >= PLANTED_DAYS_SINCE_THE_LAST_OPEN_DAY
    assert set(readings[A_COIN_CHANGED]["left out"]) == REASONS
    assert any(coin["start"] != day["last open"] and coin["tether move"] != 0 for day, coin in coins)
    assert any(coin["start"] != day["last open"] and coin["tether move"] == 0 for day, coin in coins)
    assert any(coin["close"] == coin["last price"] for _, coin in coins)


@pytest.mark.parametrize("seed", SEEDS)
def test_made_up_history_reopens_on_other_days_with_currencies_and_with_every_saturday(seed):
    readings = readings_of(history_from(*made_up_history(seed)))
    plain = {day["reopening"] for day in readings[A_COIN_CHANGED]["used"]}
    with_currencies = {day["reopening"] for day in readings[ANYTHING_CHANGED]["used"]}
    with_saturdays = {day["reopening"] for day in readings[EVERY_SATURDAY]["used"]}
    assert plain - with_currencies
    assert with_currencies - plain
    assert plain - with_saturdays
    assert any(day.weekday() == SATURDAY for day in with_saturdays - plain)


@pytest.mark.parametrize("seed", SEEDS)
def test_made_up_tether_lacks_single_dates_and_long_stretches_as_nan_and_as_missing_rows(seed):
    closes, tether = made_up_history(seed)
    history = history_from(closes, tether)
    known = history["tether"]
    assert longest_stretch_without(known, history["calendar"]) >= DAYS_OF_A_LONG_STRETCH
    assert any(day not in known and day - ONE_DAY in known and day + ONE_DAY in known for day in history["calendar"])
    assert len(tether) < len(closes)
    assert any(math.isnan(value) for value in tether)
