from __future__ import annotations

import json
import math
from pathlib import Path

import requests

import endpoints
import usd_ticker
from archive_store import write_atomic

LOGICAL = "v1/crypto/markets"
CAPS_SECONDS = 86400
CAPS_TIMEOUT = 5.0
CAPS_GAP = 0.2
CAPS_FILE = "market_caps.json"
CAPS_FIELDS = ("rank", "marketCapUsd", "supply")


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
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(moved) and top and bottom and traded and last:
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


def parse_caps(payload, prices: dict) -> dict:
    try:
        items = list(payload["data"])
    except (KeyError, TypeError):
        return {}
    caps = {}
    for item in items:
        try:
            code = item["symbol"].lower()
            price, quoted = prices.get(code), float(item["priceUsd"])
            values = (int(item["rank"]), round(float(item["marketCapUsd"])), round(float(item["supply"])))
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            continue
        if price and code not in caps and abs(quoted - price) <= CAPS_GAP * price:
            caps[code] = dict(zip(CAPS_FIELDS, values))
    return caps


def fetch_caps(session, key: str, prices: dict) -> dict:
    try:
        response = session.get(endpoints.MARKET_CAPS, headers={"Authorization": f"Bearer {key}"}, timeout=CAPS_TIMEOUT)
        response.raise_for_status()
        return parse_caps(response.json(), prices)
    except (requests.RequestException, ValueError):
        return {}


def with_caps(doc: dict, state_dir, session, key: str, now: float) -> dict:
    if not state_dir:
        return doc
    path = Path(state_dir) / CAPS_FILE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        at, caps = float(state["at"]), dict(state["caps"])
    except (OSError, ValueError, KeyError, TypeError):
        at, caps = None, {}
    if key and (at is None or now - at >= CAPS_SECONDS):
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps({"at": now, "caps": caps}).encode("utf-8"))
        fresh = fetch_caps(session, key, {c["code"]: c["usdPrice"] for c in doc["coins"]})
        print(f"market-cap: {len(fresh)} codes" if fresh else "market-cap: unavailable")
        caps = {**caps, **fresh}
        write_atomic(path, json.dumps({"at": now, "caps": caps}).encode("utf-8"))
    return {**doc, "coins": [{**c, **caps.get(c["code"], {})} for c in doc["coins"]]}
