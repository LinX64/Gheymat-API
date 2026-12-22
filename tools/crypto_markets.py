from __future__ import annotations

import usd_ticker

LOGICAL = "v1/crypto/markets"


def _rows(items, key: str, separator: str, high: str, low: str, volume: str, change: str, scale: float) -> dict:
    wanted = {f"{code.upper()}{separator}USDT": code for code in usd_ticker.PAIRS if code != "usdt"}
    stats = {}
    for item in items:
        code = wanted.get(item.get(key)) if isinstance(item, dict) else None
        if code is None:
            continue
        top, bottom = usd_ticker.positive(item.get(high)), usd_ticker.positive(item.get(low))
        traded, last = usd_ticker.positive(item.get(volume)), usd_ticker.positive(item.get("last"))
        try:
            moved = round(float(item.get(change)) * scale, 2)
        except (TypeError, ValueError):
            continue
        if top and bottom and traded and last:
            stats[code] = {"change24h": moved, "high24h": top, "low24h": bottom, "volume24h": round(traded), "last": last}
    return stats


def parse_second(payload) -> dict:
    try:
        return _rows(payload["data"]["ticker"], "symbol", "-", "high", "low", "volValue", "changeRate", 100)
    except (KeyError, TypeError):
        return {}


def parse_third(payload) -> dict:
    try:
        return _rows(payload, "currency_pair", "_", "high_24h", "low_24h", "quote_volume", "change_percentage", 1)
    except TypeError:
        return {}


def toman_digits(value: float) -> float:
    return float(round(value)) if value >= 1 else float(f"{value:.6g}")


def build(prices: dict, stats: tuple[dict, dict], usdt_toman, fetched_at: str) -> dict | None:
    second, third = stats
    coins = []
    for code in usd_ticker.PAIRS:
        price = prices.get(code)
        found = next((source[code] for source in (second, third) if code in source and price
                      and abs(source[code]["last"] - price) <= usd_ticker.SPREAD * price), None)
        if found is None:
            continue
        row = {"code": code, "usdPrice": price, **{k: v for k, v in found.items() if k != "last"}}
        if found is not second.get(code):
            del row["volume24h"]
        if usdt_toman:
            row["tomanPrice"] = toman_digits(price * usdt_toman)
        coins.append(row)
    return {"fetchedAt": fetched_at, "coins": coins} if coins else None
