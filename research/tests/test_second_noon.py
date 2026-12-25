import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import live_noon as noon
from second_noon import second

import math
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
from second_noon import quantile

FIRST = int(datetime(2026, 12, 26, tzinfo=ZoneInfo("Asia/Tehran")).timestamp())
LEVELS = {"emami": 1.82e8, "azadi": 1.71e8, "half": 9.6e7, "quarter": 5.6e7, "gerami": 2.5e7}
COLUMNS = (*LEVELS, "gram", "usdt", "world")
SHAPES = {
    "normal": (0.15, 5, 21, 4, 23),
    "friday": (0.5, 9, 19, 2, 23),
    "afternoon": (0.2, 13, 21, 2, 23),
    "late": (0.2, 21, 24, 1, 23),
    "early": (0.2, 4, 9, 1, 8),
    "noon": (0.3, 12, 13, 0, 12),
}
SETTINGS = ("days", "lead", "closed", "odd", "closures", "nights", "miss", "spoil", "drop", "tail")
MARKETS = (
    {"seed": 11, "days": 90, "lead": 3, "closed": 0.25, "odd": 0.2, "closures": ((30, 9),),
     "nights": ((50, 2),), "miss": 0.06, "spoil": 10, "drop": True, "tail": False, "looks": ()},
    {"seed": 12, "days": 150, "lead": 48, "closed": 0.08, "odd": 0.1, "closures": ((60, 7),),
     "nights": ((20, 21),), "miss": 0.04, "spoil": 12, "drop": False, "tail": True, "looks": (60,)},
    {"seed": 13, "days": 180, "lead": 72, "closed": 0.1, "odd": 0.1, "closures": ((15, 6), (100, 8)),
     "nights": ((70, 13),), "miss": 0.05, "spoil": 12, "drop": True, "tail": False, "looks": (60,)},
    {"seed": 14, "days": 210, "lead": 51, "closed": 0.06, "odd": 0.12, "closures": ((120, 11),),
     "nights": ((33, 2), (160, 9)), "miss": 0.03, "spoil": 14, "drop": True, "tail": True, "looks": (60,)},
    {"seed": 15, "days": 270, "lead": 24, "closed": 0.07, "odd": 0.08, "closures": ((200, 7),),
     "nights": ((90, 2),), "miss": 0.04, "spoil": 15, "drop": False, "tail": False, "looks": (60, 120)},
    {"seed": 16, "days": 330, "lead": 48, "closed": 0.01, "odd": 0.01, "closures": ((150, 7),),
     "nights": ((44, 2),), "miss": 0.02, "spoil": 40, "drop": True, "tail": True, "looks": (60, 120, 240)},
    {"seed": 17, "days": 330, "lead": 27, "closed": 0.15, "odd": 0.15, "closures": ((80, 8), (250, 13)),
     "nights": ((10, 2), (300, 21)), "miss": 0.05, "spoil": 12, "drop": True, "tail": False, "looks": (60, 120)},
)


def walk(rng, count, level, step):
    record = []
    for _ in range(count):
        level *= math.exp(rng.normal(0.0, step))
        record.append(level)
    return record


def mode_of(rng, odd):
    draw = rng.random()
    for share, mode in ((odd / 2, "late"), (odd / 2, "early"), (0.12, "afternoon"), (0.06, "noon"), (0.08, "single")):
        if draw < share:
            return mode
        draw -= share
    return "normal"


def day_hours(rng, mode):
    names = tuple(LEVELS)
    if mode == "single":
        return {names[int(rng.integers(0, len(names)))]: [int(rng.integers(9, 21))]}
    idle, lowest, highest, most, last = SHAPES[mode]
    chosen = {}
    for coin in names:
        if rng.random() < idle:
            continue
        hours = [int(rng.integers(lowest, highest))]
        if mode == "normal" and rng.random() < 0.3:
            hours = [8 if rng.random() < 0.5 else 12]
        for _ in range(int(rng.integers(0, most + 1))):
            following = hours[-1] + int(rng.integers(1, 4))
            if following > last:
                break
            hours.append(following)
        chosen[coin] = hours
    return chosen


def naps(rng, days):
    names = tuple(LEVELS)
    return [
        (names[int(rng.integers(0, len(names)))], int(rng.integers(1, days - 9)), int(rng.integers(4, 9)), rng.random() < 0.5)
        for _ in range(days // 45)
    ]


def schedule(rng, days, lead, closed, odd, closures):
    sleeps = naps(rng, days)
    plan = {coin: set() for coin in LEVELS}
    for day in range(-((lead + 23) // 24), days):
        if any(first <= day < first + length for first, length in closures):
            continue
        if (day + 1) % 7 == 0:
            mode = "friday" if rng.random() < 0.25 else None
        elif rng.random() < closed:
            mode = None
        else:
            mode = mode_of(rng, odd)
        chosen = day_hours(rng, mode) if mode else {}
        for coin, first, length, edge in sleeps:
            if first <= day < first + length:
                chosen.pop(coin, None)
            elif edge and day == first - 1:
                chosen[coin] = [8]
        for coin, hours in chosen.items():
            plan[coin].update(lead + 24 * day + hour for hour in hours)
    return plan


def coin_record(rng, count, level, changes, gram):
    record, past, last = [], [level], 0
    for hour in range(count):
        if hour in changes:
            if len(past) > 1 and rng.random() < 0.12:
                level = past[-2]
            else:
                pull = 0.6 * math.log(gram[hour] / gram[last])
                level = round(level * math.exp(pull + rng.normal(0.0, 0.004)), -3)
            if level != past[-1]:
                past.append(level)
            last = hour
        record.append(level)
    return record


def wrong_unit(rng, record, lead, days, starts):
    first = lead + 24 * int(rng.integers(0, days)) + starts[int(rng.integers(0, len(starts)))]
    for hour in range(first, min(first + int(rng.integers(1, 5)), len(record))):
        record[hour] *= 10


def lose(rng, record, lead, days, miss, bursts):
    last = len(record) - 1
    for hour in range(last):
        if rng.random() < miss:
            record[hour] = math.nan
    for _ in range(bursts):
        first = lead + 24 * int(rng.integers(0, days)) + (5, 6, 9, 10, 17, 18)[int(rng.integers(0, 6))]
        for hour in range(first, min(first + int(rng.integers(3, 6)), last)):
            record[hour] = math.nan


def market(rng, days, lead, closed, odd, closures, nights, miss, spoil, drop, tail):
    hours = lead + 24 * days
    full = hours + (1 if tail else 0)
    gram = walk(rng, full, 4.1e7, 0.004)
    records = {"gram": list(gram), "usdt": walk(rng, full, 1.21e6, 0.003), "world": walk(rng, hours, 4300.0, 0.002)}
    plan = schedule(rng, days, lead, closed, odd, closures)
    for coin, level in LEVELS.items():
        changes = {hour for hour in plan[coin] if 0 <= hour < hours}
        records[coin] = coin_record(rng, full, level, changes, gram)
    names = tuple(LEVELS)
    for _ in range(2 * (days // spoil)):
        wrong_unit(rng, records[names[int(rng.integers(0, len(names)))]], lead, days, (3, 7, 8, 10, 11, 12, 18, 19, 20))
    for _ in range(days // spoil):
        wrong_unit(rng, records["usdt"], lead, days, (2, 6, 7, 8, 13))
    for name in COLUMNS:
        lose(rng, records[name], lead, days, miss, days // spoil)
    lost = {lead + 24 * day + hour + step for day, hour in nights for step in range(24)}
    rows = {}
    for name in COLUMNS:
        shift = 1800 if name == "world" else 0
        for hour, value in enumerate(records[name]):
            if hour in lost and drop:
                continue
            stamp = FIRST + 3600 * (hour - lead) + shift
            rows.setdefault(stamp, {})[name] = math.nan if hour in lost else value
    stamps = sorted(rows)
    return stamps, {name: [rows[stamp].get(name, math.nan) for stamp in stamps] for name in COLUMNS}


def table(spec):
    rng = np.random.default_rng(spec["seed"])
    stamps, columns = market(rng, **{key: spec[key] for key in SETTINGS})
    index = pd.to_datetime(stamps, unit="s", utc=True).tz_convert("Asia/Tehran")
    return pd.DataFrame(columns, index=index)


def listed(frame):
    moments = [stamp.to_pydatetime() for stamp in frame.index]
    return {
        name: [(moment, None if value != value else value) for moment, value in zip(moments, frame[name].tolist())]
        for name in frame.columns
    }


def test_quantile_matches_the_table():
    assert abs(quantile(11) - 3.10581) < 5e-6
    assert abs(quantile(23) - 2.80734) < 5e-6
    assert abs(quantile(47) - 2.68456) < 5e-6


@pytest.mark.parametrize("spec", MARKETS, ids=[f"seed{spec['seed']}" for spec in MARKETS])
def test_second_program_agrees(spec):
    frame = table(spec)
    prices = listed(frame)
    ours = second(prices)
    theirs = noon.study(frame)["noon"]
    sizes = [look["days"] for look in ours["looks"]]
    assert sizes[: len(spec["looks"])] == list(spec["looks"])
    assert ours["openDays"] >= 15
    assert theirs["openDays"] == ours["openDays"]
    assert [look["days"] for look in theirs["looks"]] == sizes
    for mine, other in zip(ours["looks"], theirs["looks"]):
        for key in ("gain", "low", "high"):
            assert abs(mine[key] - other[key]) <= 1e-9, (mine["days"], key)
