from __future__ import annotations

import math
from datetime import UTC, datetime
from statistics import fmean, median

import day_record as dr
import gheymat_forecast as fc
from suggestion_market import decimals, frames, newest
from suggestion_score import DAY, HOUR, costs_of

PIVOT = 3
JOIN_ATR = 0.35
LEVELS = 3
LEVEL_DAYS = 120
MOVE_DAYS = 60
NEWS_LEAD = 2 * HOUR
WINDOW = 4
BIG_MOVE = 0.9
LOOK_AHEAD = 10
HELD_ATR = 0.5
CHECK_DAYS = 365


def ema(values: list[float], span: int) -> float:
    share, out = 2 / (span + 1), values[0]
    for value in values[1:]:
        out += share * (value - out)
    return out


def smoothed(values: list[float], span: int) -> float:
    out = fmean(values[:span])
    for value in values[span:]:
        out += (value - out) / span
    return out


def atr(candles: list[tuple], span: int = 14) -> float:
    ranges = [max(high, before[3]) - min(low, before[3]) for before, (_, high, low, *_) in zip(candles, candles[1:])]
    return smoothed(ranges, span)


def rsi(closes: list[float], span: int = 14) -> float:
    moves = [b - a for a, b in zip(closes, closes[1:])]
    up, down = smoothed([max(m, 0) for m in moves], span), smoothed([max(-m, 0) for m in moves], span)
    return 100 * up / (up + down) if up + down else 50.0


def frame_facts(candles: dict, digits: int) -> dict:
    rows = [candles[t] for t in sorted(candles)]
    closes, volumes = [c[3] for c in rows], [c[4] for c in rows]
    usual = fmean(volumes[-21:-1])
    return {"ema20": round(ema(closes, 20), digits), "ema50": round(ema(closes, 50), digits), "rsi14": round(rsi(closes)),
            "atr14": round(atr(rows), digits), "high20": round(max(c[1] for c in rows[-20:]), digits), "low20": round(min(c[2] for c in rows[-20:]), digits),
            "volume_ratio": round(volumes[-1] / usual, 2) if usual else None,
            "change20_percent": round(100 * (closes[-1] / closes[-21] - 1), 2)}


def pivots(rows: list[tuple]) -> list[float]:
    out = []
    for i in range(PIVOT, len(rows) - PIVOT):
        near = rows[i - PIVOT:i + PIVOT + 1]
        if rows[i][1] == max(c[1] for c in near):
            out.append(rows[i][1])
        if rows[i][2] == min(c[2] for c in near):
            out.append(rows[i][2])
    return sorted(out)


def joined(prices: list[float], width: float) -> list[tuple[float, int]]:
    groups: list[list[float]] = []
    for price in prices:
        if groups and price - fmean(groups[-1]) <= width:
            groups[-1].append(price)
        else:
            groups.append([price])
    return [(fmean(g), len(g)) for g in groups]


def key_levels(rows: list[tuple], price: float, size: float, digits: int) -> dict:
    found = [(round(level, digits), count) for level, count in joined(pivots(rows), JOIN_ATR * size)]
    below, above = [f for f in found if f[0] < price][::-1], [f for f in found if f[0] > price]
    return {name: [{"price": level, "touches": count} for level, count in side[:LEVELS]]
            for name, side in (("support", below), ("resistance", above))}


def daily_series(days: dict) -> tuple[fc.Series, list]:
    closes = [(datetime.fromtimestamp(t, UTC).date(), days[t][3]) for t in sorted(days)]
    return fc.Series(closes), [d for d, _ in closes]


def usual_move(closes: list[float]) -> dict:
    moves = sorted(abs(b / a - 1) for a, b in zip(closes[-MOVE_DAYS - 1:], closes[-MOVE_DAYS:]))
    return {"median_percent": round(100 * median(moves), 2), "large_percent": round(100 * fc.quantile(moves, fc.BAND), 2),
            "days": len(moves)}


def expected_range(days: dict, price: float, digits: int) -> dict | None:
    series, dates = daily_series(days)
    bands = dr.bands_at(series, dr.next_day_returns(series, dates, set()), dates[-1])
    if bands is None:
        return None
    low, high = (round(price * math.exp(edge), digits) for edge in bands["follows"])
    return {"low": low, "high": high, "hours": 24, "share": fc.BAND}


def biggest_move(hours: dict) -> dict:
    times = sorted(hours)
    moves = [(t, hours[t][3] / hours[t - WINDOW * HOUR][3] - 1) for t in times if t - WINDOW * HOUR in hours]
    at, move = max(moves[-24:], key=lambda m: abs(m[1]))
    usual = median(abs(m) for _, m in moves)
    return {"from": at + HOUR - WINDOW * HOUR, "to": at + HOUR, "change_percent": round(100 * move, 2),
            "times_usual": round(abs(move) / usual, 1) if usual else None}


def seen_near(news: list[tuple], start: float, end: float) -> list[str]:
    return [ident for seen, ident in news if start - NEWS_LEAD <= seen <= end]


def build(found: dict) -> dict:
    hours, days = found["hours"], found["days"]
    digits = decimals(hours[max(hours)][3])
    price = round(hours[max(hours)][3], digits)
    rows = [days[t] for t in sorted(days)]
    size = atr(rows)
    return {"price": price, "price_at": max(hours) + HOUR, "decimals": digits, "atr_day": round(size, digits),
            "frames": {name: frame_facts(candles, digits) for name, candles in frames(found).items()},
            "levels": key_levels(rows[-LEVEL_DAYS:], price, size, digits),
            "usual_move": usual_move([c[3] for c in rows]), "expected_range": expected_range(days, price, digits),
            "biggest_move": biggest_move(newest(hours, 24 * 30))}


def position_size(market: str, account: float, risk_percent: float, entry: float, stop: float) -> dict:
    side = costs_of(market)["side"]
    lost = abs(entry - stop) + side * (entry + stop)
    wanted = account * risk_percent / 100 / lost
    units = min(wanted, account / (entry * (1 + side)))
    return {"units": units, "value": units * entry, "loss_at_stop": units * lost, "limited_by_account": units < wanted}


def held(rows: list[tuple], level: float, size: float, below: bool) -> bool | None:
    touched = False
    for _, high, low, close, _ in rows:
        touched = touched or (low <= level if below else high >= level)
        if touched and (level - close if below else close - level) >= HELD_ATR * size:
            return False
        if touched and (close - level if below else level - close) >= HELD_ATR * size:
            return True
    return False if touched else None


def check_levels(days: dict) -> dict:
    rows = [days[t] for t in sorted(days)]
    out = {name: {"reached": 0, "held": 0} for name in ("levels", "other")}
    for i in range(max(LEVEL_DAYS, len(rows) - CHECK_DAYS), len(rows) - LOOK_AHEAD):
        past, price = rows[i - LEVEL_DAYS:i], rows[i - 1][3]
        size, after = atr(past), rows[i:i + LOOK_AHEAD]
        found = key_levels(past, price, size, decimals(price))
        for name, sign in (("support", -1), ("resistance", 1)):
            for level in [x["price"] for x in found[name][:1]]:
                for kind, tested in (("levels", level), ("other", level + sign * HELD_ATR * size)):
                    kept = held(after, tested, size, below=sign < 0)
                    out[kind]["reached"] += kept is not None
                    out[kind]["held"] += bool(kept)
    return out


def check_ranges(days: dict) -> dict:
    series, dates = daily_series(days)
    returns = dr.next_day_returns(series, dates, set())
    out = {"days": 0, "inside": 0, "score": 0.0, "fixed_inside": 0, "fixed_score": 0.0, "usual_days": 0, "usual_inside": 0}
    for i, (basis, _, move, _) in list(enumerate(returns))[-CHECK_DAYS:]:
        if i >= MOVE_DAYS:
            limit = fc.quantile(sorted(abs(r) for _, _, r, _ in returns[i - MOVE_DAYS:i]), fc.BAND)
            out["usual_days"] += 1
            out["usual_inside"] += abs(move) <= limit
        bands = dr.bands_at(series, returns, basis)
        if bands is None:
            continue
        out["days"] += 1
        for name, (low, high) in (("", bands["follows"]), ("fixed_", bands["fixed"])):
            out[f"{name}inside"] += low <= move <= high
            out[f"{name}score"] += fc.interval_score(math.exp(low), math.exp(high), math.exp(move))
    return out


def check_news(hours: dict, news: list[tuple]) -> dict:
    first = min((seen for seen, _ in news), default=math.inf)
    moves = [(t, abs(hours[t][3] / hours[t - WINDOW * HOUR][3] - 1)) for t in sorted(hours)[::WINDOW]
             if t - WINDOW * HOUR in hours and t - WINDOW * HOUR >= first]
    if not moves:
        return {"big": 0, "big_with_news": 0, "other": 0, "other_with_news": 0}
    limit = fc.quantile(sorted(m for _, m in moves), BIG_MOVE)
    out = {"big": 0, "big_with_news": 0, "other": 0, "other_with_news": 0}
    for t, move in moves:
        kind = "big" if move > limit else "other"
        out[kind] += 1
        out[f"{kind}_with_news"] += bool(seen_near(news, t + HOUR - WINDOW * HOUR, t + HOUR))
    return out


def checks(found: dict, news: list[tuple]) -> dict:
    return {"levels": check_levels(found["days"]), "ranges": check_ranges(found["days"]),
            "news": check_news(found["hours"], news), "from": min(found["days"]), "to": max(found["days"]) + DAY}
