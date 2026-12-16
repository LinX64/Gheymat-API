from __future__ import annotations

import math
from statistics import median

APART = 0.05
FRESH_SECONDS = 1800
MIN_ROWS = 10
KINDS = ("currency", "coin")


def _positive(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _sells(rates) -> dict:
    return {r.get("code"): r["sell"] for r in rates
            if isinstance(r, dict) and r.get("kind") in KINDS and _positive(r.get("sell"))}


def crossed(rates) -> int:
    return sum(1 for r in rates if isinstance(r, dict) and _positive(r.get("buy")) and _positive(r.get("sell"))
               and r["buy"] > r["sell"])


def apart(previous_rates, rates) -> int | None:
    before = _sells(previous_rates)
    moves = [math.log(sell / before[code]) for code, sell in _sells(rates).items() if code in before]
    if len(moves) < MIN_ROWS:
        return None
    middle = median(moves)
    return sum(1 for move in moves if abs(move - middle) > APART)


def line(previous, rates, age) -> str:
    found = None
    if isinstance(previous, dict) and isinstance(previous.get("rates"), list) and age is not None and age <= FRESH_SECONDS:
        found = apart(previous["rates"], rates)
    return f"rates check: crossed={crossed(rates)} apart={'n/a' if found is None else found}"
