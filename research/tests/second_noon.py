import math
from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")
COINS = ("emami", "azadi", "half", "quarter", "gerami")
REFERENCES = ("gram", "world", "usdt")
FIRST_DAY = date(2026, 12, 26)
FRIDAY = 4
OLDEST = 3 * 3600
LONGEST_REST = 5 * 86400
WRONG_MOVE = 0.25
WEIGHT = 0.2
LOOKS = (60, 120, 240)
BLOCK = 5
LEVEL = 0.99
INTERVAL = "ratio"


def density(value, freedom):
    scale = math.exp(math.lgamma((freedom + 1) / 2) - math.lgamma(freedom / 2))
    return scale / math.sqrt(freedom * math.pi) * (1 + value * value / freedom) ** (-(freedom + 1) / 2)


def below(value, freedom, steps=4000):
    width = value / steps
    total = density(0.0, freedom) + density(value, freedom)
    for step in range(1, steps):
        total += (4 if step % 2 else 2) * density(step * width, freedom)
    return 0.5 + total * width / 3


@lru_cache(maxsize=None)
def quantile(freedom, level=LEVEL):
    target = 1 - (1 - level) / 2
    low, high = 0.0, 1.0
    while below(high, freedom) < target:
        low, high = high, high * 2
    for _ in range(60):
        middle = (low + high) / 2
        if below(middle, freedom) < target:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def recorded(points):
    times, values = [], []
    for stamp, value in points:
        if value is not None and value == value:
            times.append(stamp.timestamp())
            values.append(float(value))
    return times, values


def moment(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), tzinfo=TEHRAN).timestamp()


def newest(series, at):
    place = bisect_right(series[0], at) - 1
    if place < 0 or at - series[0][place] > OLDEST:
        return None
    return place


def price(series, at):
    place = newest(series, at)
    return None if place is None else series[1][place]


def start(series, eight):
    place = newest(series, eight)
    if place is None:
        return None
    times, values = series
    first = place
    while first > 0 and values[first - 1] == values[place]:
        first -= 1
    if first == 0 or eight - times[first] > LONGEST_REST:
        return None
    return values[place], times[first]


def signal(references, since, eight):
    total = 0.0
    for series in references:
        before, after = price(series, since), price(series, eight)
        if before is None or after is None:
            return None
        move = math.log(after / before)
        if abs(move) > WRONG_MOVE:
            return None
        total += move
    return total / 2


def changed(series, eight, evening):
    before, after = price(series, eight), price(series, evening)
    if before is None or after is None or before == after:
        return False
    return abs(math.log(after / before)) <= WRONG_MOVE


def errors(series, references, eight, noon):
    begun = start(series, eight)
    if begun is None:
        return None
    base, since = begun
    pull = signal(references, since, eight)
    target = price(series, noon)
    if pull is None or target is None:
        return None
    move = math.log(target / base)
    if abs(move) > WRONG_MOVE:
        return None
    return abs(move - WEIGHT * pull), abs(move)


def scored_days(prices):
    series = {name: recorded(points) for name, points in prices.items()}
    ends = [times[-1] for times, _ in series.values() if times]
    coins = [series[name] for name in COINS]
    references = [series[name] for name in REFERENCES]
    scored = []
    day = FIRST_DAY
    while ends and moment(day + timedelta(days=1), 0) <= max(ends):
        eight, noon, evening = moment(day, 8), moment(day, 12), moment(day, 20, 45)
        if day.weekday() != FRIDAY and any(changed(coin, eight, evening) for coin in coins):
            pairs = [pair for pair in (errors(coin, references, eight, noon) for coin in coins) if pair is not None]
            if pairs:
                forecast = sum(pair[0] for pair in pairs) / len(pairs)
                same = sum(pair[1] for pair in pairs) / len(pairs)
                scored.append((day, forecast, same))
        day += timedelta(days=1)
    return scored


def spread(forecast, same, method=INTERVAL):
    count = len(forecast)
    ours, theirs = sum(forecast), sum(same)
    if method == "jackknife":
        left = [1 - (ours - a) / (theirs - b) for a, b in zip(forecast, same)]
        middle = sum(left) / count
        return math.sqrt((count - 1) / count * sum((gain - middle) ** 2 for gain in left))
    if method == "ratio":
        ratio = ours / theirs
        rest = sum((a - ratio * b) ** 2 for a, b in zip(forecast, same))
        return math.sqrt(count / (count - 1) * rest) / theirs
    if method == "difference":
        middle = (theirs - ours) / count
        rest = sum((b - a - middle) ** 2 for a, b in zip(forecast, same))
        return math.sqrt(rest / (count - 1) / count) / (theirs / count)
    raise ValueError(method)


def look(scored, size):
    blocks = range(0, size, BLOCK)
    forecast = [sum(day[1] for day in scored[first:first + BLOCK]) for first in blocks]
    same = [sum(day[2] for day in scored[first:first + BLOCK]) for first in blocks]
    gain = 1 - sum(forecast) / sum(same)
    reach = quantile(len(forecast) - 1) * spread(forecast, same)
    return {"days": size, "gain": gain, "low": gain - reach, "high": gain + reach}


def second(prices):
    scored = scored_days(prices)
    return {"openDays": len(scored), "looks": [look(scored, size) for size in LOOKS if len(scored) >= size]}
