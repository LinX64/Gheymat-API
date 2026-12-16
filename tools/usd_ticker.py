from __future__ import annotations

import math
import sys

import requests

URL = "https://api.kraken.com/0/public/Ticker"
TIMEOUT = 5
PAIRS = {
    "btc": ("XBTUSD", "XXBTZUSD"),
    "eth": ("ETHUSD", "XETHZUSD"),
    "xrp": ("XRPUSD", "XXRPZUSD"),
    "bch": ("BCHUSD", "BCHUSD"),
    "ltc": ("LTCUSD", "XLTCZUSD"),
    "bnb": ("BNBUSD", "BNBUSD"),
    "usdt": ("USDTUSD", "USDTZUSD"),
    "sol": ("SOLUSD", "SOLUSD"),
    "doge": ("DOGEUSD", "XDGUSD"),
    "ton": ("TONUSD", "TONUSD"),
    "trx": ("TRXUSD", "TRXUSD"),
    "ada": ("ADAUSD", "ADAUSD"),
    "link": ("LINKUSD", "LINKUSD"),
    "dot": ("DOTUSD", "DOTUSD"),
    "avax": ("AVAXUSD", "AVAXUSD"),
    "atom": ("ATOMUSD", "ATOMUSD"),
    "xlm": ("XLMUSD", "XXLMZUSD"),
    "sui": ("SUIUSD", "SUIUSD"),
}


def parse(payload) -> dict[str, float]:
    try:
        if payload.get("error"):
            return {}
        result = payload["result"]
    except (AttributeError, KeyError, TypeError):
        return {}
    prices = {}
    for code, (_, alias) in PAIRS.items():
        try:
            price = float(result[alias]["c"][0])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if math.isfinite(price) and price > 0:
            prices[code] = price
    return prices


def fetch(session) -> dict[str, float]:
    pairs = ",".join(pair for pair, _ in PAIRS.values())
    try:
        r = session.get(URL, params={"pair": pairs}, timeout=TIMEOUT)
        r.raise_for_status()
        prices = parse(r.json())
    except (requests.RequestException, ValueError):
        prices = {}
    if not prices:
        print("usd-ticker: unavailable", file=sys.stderr)
    return prices


def new_rows(prices: dict[str, float], instruments: list[dict]) -> list[dict]:
    rows = []
    for ins in instruments:
        code = ins["code"]
        if ins["kind"] != "crypto" or ins["quote"] != "usd" or ins.get("bonbast_key") or code not in prices:
            continue
        rows.append({
            "code": code, "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"],
            "buy": None, "sell": None, "price": prices[code],
            "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"], "computed": False,
            "buyRaw": None, "sellRaw": None,
        })
    return rows


def annotate(rates: list[dict], prices: dict[str, float]) -> list[dict]:
    usdt = next((r.get("price") for r in rates if r["code"] == "usdt" and r.get("quote") == "toman"), None)
    for r in rates:
        if r["kind"] != "crypto" or r["code"] not in prices:
            continue
        r["usdPrice"] = prices[r["code"]]
        if r["quote"] == "usd" and usdt:
            r["tomanPrice"] = float(round(prices[r["code"]] * usdt))
    return rates
