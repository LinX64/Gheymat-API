from __future__ import annotations

import math
import sys
import time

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
    "hype": ("HYPEUSD", "HYPEUSD"),
    "zec": ("ZECUSD", "XZECZUSD"),
    "xmr": ("XMRUSD", "XXMRZUSD"),
    "wbt": ("WBTUSD", "WBTUSD"),
    "cc": ("CCUSD", "CCUSD"),
    "near": ("NEARUSD", "NEARUSD"),
    "uni": ("UNIUSD", "UNIUSD"),
    "hbar": ("HBARUSD", "HBARUSD"),
    "shib": ("SHIBUSD", "SHIBUSD"),
    "tao": ("TAOUSD", "TAOUSD"),
    "cro": ("CROUSD", "CROUSD"),
    "okb": ("OKBUSD", "OKBUSD"),
    "qnt": ("QNTUSD", "QNTUSD"),
    "pepe": ("PEPEUSD", "PEPEUSD"),
    "aave": ("AAVEUSD", "AAVEUSD"),
    "jst": ("JSTUSD", "JSTUSD"),
    "vvv": ("VVVUSD", "VVVUSD"),
    "sky": ("SKYUSD", "SKYUSD"),
    "ondo": ("ONDOUSD", "ONDOUSD"),
    "morpho": ("MORPHOUSD", "MORPHOUSD"),
    "bgb": ("BGBUSD", "BGBUSD"),
    "algo": ("ALGOUSD", "ALGOUSD"),
    "pump": ("PUMPUSD", "PUMPUSD"),
    "pieverse": ("PIEVERSEUSD", "PIEVERSEUSD"),
    "icp": ("ICPUSD", "ICPUSD"),
    "wld": ("WLDUSD", "WLDUSD"),
    "etc": ("ETCUSD", "XETCZUSD"),
    "arb": ("ARBUSD", "ARBUSD"),
    "mnt": ("MNTUSD", "MNTUSD"),
    "aster": ("ASTERUSD", "ASTERUSD"),
    "pol": ("POLUSD", "POLUSD"),
    "jup": ("JUPUSD", "JUPUSD"),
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


def unknown_pair(payload) -> bool:
    try:
        return any("Unknown asset pair" in e for e in payload.get("error") or [])
    except (AttributeError, TypeError):
        return False


def get_payload(session, pairs: str, timeout: float):
    try:
        r = session.get(URL, params={"pair": pairs}, timeout=timeout / 2)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError):
        return None


def fetch(session) -> dict[str, float]:
    deadline = time.monotonic() + TIMEOUT
    batch = get_payload(session, ",".join(pair for pair, _ in PAIRS.values()), TIMEOUT)
    prices = parse(batch)
    if not prices and unknown_pair(batch):
        for pair, _ in PAIRS.values():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            prices.update(parse(get_payload(session, pair, remaining)))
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
