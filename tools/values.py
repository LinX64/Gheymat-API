from __future__ import annotations

import math


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_positive(value) -> bool:
    return is_number(value) and value > 0


def is_price(value) -> bool:
    return is_number(value) and math.isfinite(value) and value > 0


def positive(value):
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def flag_icon(flag) -> str | None:
    if not isinstance(flag, str):
        return None
    letters = [ord(c) - 0x1F1E6 for c in flag]
    if len(letters) != 2 or not all(0 <= n < 26 for n in letters):
        return None
    return f"/icons/flags/1/{''.join(chr(ord('a') + n) for n in letters)}.png"


def rate_row(ins: dict, **values) -> dict:
    return {
        "code": ins["code"], "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"],
        "buy": None, "sell": None, "price": None,
        "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"],
        "icon": flag_icon(ins["flag"]), "computed": False,
        "buyRaw": None, "sellRaw": None, **values,
    }
