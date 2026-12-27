from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import NormalDist, fmean

from gheymat_forecast import quantile

RULES_FILE = Path(__file__).resolve().parent / "suggestion_rules.json"
RULES = json.loads(RULES_FILE.read_text(encoding="utf-8"))
HOUR, DAY = 3600, 86400
COSTS, SCORE, GATE = RULES["costs"], RULES["score"], RULES["gate"]
OPEN_STATES = ("waiting", "running")


def rules_id() -> str:
    return hashlib.sha256(RULES_FILE.read_bytes()).hexdigest()[:12]


def whole_hour(moment: float) -> int:
    return int(moment // HOUR * HOUR)


def first_hour(made: float) -> int:
    return math.ceil(made / HOUR) * HOUR


def end_of(candles: dict) -> int:
    return max(candles) + HOUR if candles else 0


def fill_price(idea: dict) -> float:
    return idea["entry_high"] if idea["side"] == "buy" else idea["entry_low"]


def costs_of(market: str) -> dict:
    return RULES["costs_by_market"].get(market, COSTS)


def cost(idea: dict, leave: float, seconds: float) -> float:
    fill, rate = fill_price(idea), costs_of(idea["market"])
    held = rate["sell_per_day"] * fill * seconds / DAY if idea["side"] == "sell" else 0.0
    return rate["side"] * (fill + leave) + held


def reached(idea: dict, candle, level: float, *, stop: bool) -> bool:
    _, high, low, *_ = candle
    return low <= level if (idea["side"] == "buy") == stop else high >= level


def closed(idea: dict, entered: int, leave: float, at: int, reason: str) -> dict:
    fill = fill_price(idea)
    sign = 1 if idea["side"] == "buy" else -1
    gain = sign * (leave - fill) - cost(idea, leave, at - entered)
    r = gain / abs(fill - idea["stop"])
    return {"state": "closed", "reason": reason, "entered": entered, "closed_at": at, "exit": leave, "r": r,
            "won": r > 0, "change_percent": 100 * gain / fill}


def before_entry(idea: dict, candle, t: int) -> dict | None:
    _, high, low, *_ = candle
    if low <= idea["entry_high"] and high >= idea["entry_low"]:
        if reached(idea, candle, idea["stop"], stop=True):
            return closed(idea, t, idea["stop"], t + HOUR, "stop")
        return {"state": "running", "entered": t}
    beyond = idea["price"] >= idea["entry_low"] if idea["side"] == "buy" else idea["price"] <= idea["entry_high"]
    if beyond and reached(idea, candle, idea["stop"], stop=True):
        return closed(idea, t, idea["stop"], t + HOUR, "stop")
    if reached(idea, candle, idea["stop"], stop=True) or reached(idea, candle, idea["targets"][0], stop=False):
        return {"state": "never_entered", "closed_at": t + HOUR}
    return None


def after_entry(idea: dict, candle, t: int, entered: int) -> dict | None:
    if reached(idea, candle, idea["stop"], stop=True):
        worse = min if idea["side"] == "buy" else max
        return closed(idea, entered, worse(candle[0], idea["stop"]), t + HOUR, "stop")
    if reached(idea, candle, idea["targets"][0], stop=False):
        return closed(idea, entered, idea["targets"][0], t + HOUR, "target")
    return None


def score(idea: dict, candles: dict, as_of: int | None = None) -> dict:
    as_of = end_of(candles) if as_of is None else as_of
    now, last, until = {"state": "waiting"}, None, idea["until"]
    for t in range(first_hour(idea["made"]), min(until, as_of) - HOUR + 1, HOUR):
        candle = candles.get(t)
        if candle is None:
            if as_of - (t + HOUR) < SCORE["gap_hours"] * HOUR:
                return now
            return closed(idea, now.get("entered", t), idea["stop"], t + HOUR, "unknown")
        if now["state"] == "waiting":
            now = before_entry(idea, candle, t) or now
        else:
            now = after_entry(idea, candle, t, now["entered"]) or now
        if now["state"] not in OPEN_STATES:
            return now
        last = candle
    if until > as_of:
        return now
    if now["state"] == "waiting":
        return {"state": "never_entered", "closed_at": until}
    return closed(idea, now["entered"], last[3], until, "expired")


def in_order(ideas: list[dict], results: list[dict]) -> list[tuple[dict, dict]]:
    done = [(i, r) for i, r in zip(ideas, results) if r["state"] == "closed"]
    return sorted(done, key=lambda pair: (pair[1]["closed_at"], pair[0]["id"]))


def worst_fall(values: list[float]) -> float:
    total = top = worst = 0.0
    for value in values:
        total += value
        top = max(top, total)
        worst = max(worst, top - total)
    return worst


def summary(ideas: list[dict], results: list[dict]) -> dict:
    gains = [r["r"] for _, r in in_order(ideas, results)]
    total, fall = sum(gains), worst_fall(gains)
    recent = gains[-SCORE["recent"]:]
    states = [r["state"] for r in results]
    return {"made": len(ideas), **{s: states.count(s) for s in ("closed", *OPEN_STATES, "never_entered")},
            "total": total, "mean": fmean(gains) if gains else None,
            "hit_rate": sum(g > 0 for g in gains) / len(gains) if gains else None, "worst_fall": fall,
            "return_percent": SCORE["risk_percent"] * total, "worst_fall_percent": SCORE["risk_percent"] * fall,
            "recent_poor": len(recent) == SCORE["recent"] and sum(recent) < 0}


def holding(market: str, candles: dict, made: float) -> dict | None:
    closes = [candles[t][3] for t in sorted(candles) if t + HOUR >= whole_hour(made)]
    if len(closes) < 2:
        return None
    top, worst = closes[0], 0.0
    for price in closes:
        top = max(top, price)
        worst = max(worst, 1 - price / top)
    return {"return_percent": 100 * (closes[-1] / closes[0] - 1 - 2 * costs_of(market)["side"]), "worst_fall_percent": 100 * worst}


def moved(idea: dict, slot: float, price: float) -> dict:
    def level(value: float) -> float:
        return price * (value / idea["price"])

    return {"market": idea["market"], "side": idea["side"], "price": price, "entry_low": level(idea["entry_low"]),
            "entry_high": level(idea["entry_high"]), "stop": level(idea["stop"]), "targets": [level(idea["targets"][0])], "made": slot,
            "until": whole_hour(slot + idea["until"] - idea["made"])}


def random_result(idea: dict, candles: dict, slots: list[float], as_of: int) -> tuple[float, float]:
    span = idea["until"] - idea["made"]
    usable = [s for s in sorted(slots) if s + span <= as_of and whole_hour(s) - HOUR in candles]
    if not usable:
        return 0.0, 0.0
    known: dict = {}
    gains = []
    for k in range(RULES["random"]["draws"]):
        u = int(hashlib.sha256(f"{idea['id']}:{k}".encode()).hexdigest(), 16)
        slot = usable[u % len(usable)]
        if slot not in known:
            known[slot] = score(moved(idea, slot, candles[whole_hour(slot) - HOUR][3]), candles, as_of)
        if known[slot]["state"] == "closed":
            gains.append(known[slot]["r"])
    return (fmean(gains), sum(g > 0 for g in gains) / len(gains)) if gains else (0.0, 0.0)


def by_day(rows: list[tuple[dict, float]], start: int, days: int) -> tuple[list[float], list[int]]:
    sums, counts = [0.0] * days, [0] * days
    for idea, value in rows:
        day = int((idea["made"] - start) // DAY)
        if 0 <= day < days:
            sums[day] += value
            counts[day] += 1
    return sums, counts


def running_sums(values: list) -> list:
    out = [0]
    for value in values:
        out.append(out[-1] + value)
    return out


def resampled(sums: list[float], counts: list[int]) -> list[float]:
    n, size = len(sums), GATE["block_days"]
    if n < size:
        return []
    rng, starts, blocks = random.Random(GATE["seed"]), range(n - size + 1), math.ceil(n / size)
    lengths = [size] * (blocks - 1) + [n - size * (blocks - 1)]
    s, c = running_sums(sums), running_sums(counts)
    out = []
    for _ in range(GATE["draws"]):
        picks = list(zip(rng.choices(starts, k=blocks), lengths))
        number = sum(c[a + m] - c[a] for a, m in picks)
        if number:
            out.append(sum(s[a + m] - s[a] for a, m in picks) / number)
    return sorted(out)


def limits(values: list[float], tail: float) -> list[float] | None:
    return [quantile(values, tail), quantile(values, 1 - tail)] if values else None


def start_of_day(moment: float) -> int:
    return int(moment // DAY * DAY)


def intervals(rows: list[tuple[dict, float]], start: int, days: int) -> dict:
    values = resampled(*by_day(rows, start, days))
    return {"plain": limits(values, GATE["error"] / 2),
            "strict": limits(values, GATE["error"] / len(GATE["look_days"]) / 2)}


def look(done: list[tuple[dict, dict]], edges: dict, start: int, days: int) -> dict:
    seen = [(i, r) for i, r in done if r["closed_at"] <= start + days * DAY]
    gains = intervals([(i, r["r"]) for i, r in seen], start, days)
    better = intervals([(i, r["r"] - edges[i["id"]]) for i, r in seen], start, days)
    enough = len(seen) >= GATE["min_closed"]
    above = all(found["strict"] is not None and found["strict"][0] > 0 for found in (gains, better))
    return {"day": days, "closed": len(seen), "r": gains, "edge": better, "passed": enough and above}


def gate(ideas: list[dict], results: list[dict], candles: dict, slots: dict, now: float, first: float,
         looks: tuple = ()) -> dict:
    start, looks = start_of_day(first), list(looks)
    done = in_order(ideas, results)
    for days in GATE["look_days"][len(looks):]:
        moment = start + days * DAY
        if now < moment + SCORE["gap_hours"] * HOUR:
            break
        edges = {i["id"]: random_result(i, known_at(candles[i["market"]], moment), slots[i["market"]], moment)[0]
                 for i, r in done if r["closed_at"] <= moment}
        looks.append(look(done, edges, start, days))
    passed = any(found["passed"] for found in looks)
    over = len(looks) == len(GATE["look_days"])
    last = [r["r"] for _, r in done][-SCORE["pause_after"]:]
    return {"state": "passed" if passed else "failed" if over else "recording", "looks": looks,
            "paused": sum(last) < 0,
            "next_look": None if over else iso_day(start + GATE["look_days"][len(looks)] * DAY)}


def useless(ideas: list[dict], results: list[dict], first: float) -> bool:
    rule, start = RULES["checkpoints"], start_of_day(first)
    rows = [(i, r["r"]) for i, r in in_order(ideas, results)]
    for number in rule["closed"]:
        if len(rows) < number:
            break
        seen = rows[:number]
        limit = intervals(seen, start, int((max(i["made"] for i, _ in seen) - start) // DAY) + 1)["plain"]
        if limit and limit[1] < rule["useful"]:
            return True
    return False


def known_at(candles: dict, moment: int) -> dict:
    return {t: candle for t, candle in candles.items() if t + HOUR <= moment}


def iso_day(moment: float) -> str:
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=moment)).date().isoformat()


def needed(edge: float) -> int:
    plan, normal = RULES["size"], NormalDist()
    z = normal.inv_cdf(1 - GATE["error"] / len(GATE["look_days"]) / 2) + normal.inv_cdf(plan["power"])
    return math.ceil(plan["overlap"] * (z * plan["sd"] / edge) ** 2)
