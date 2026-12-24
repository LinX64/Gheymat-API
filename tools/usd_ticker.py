from __future__ import annotations

import math
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait

import requests
import endpoints

URL = endpoints.TICKER_FIRST
SECOND_URL = endpoints.TICKER_SECOND
THIRD_URL = endpoints.TICKER_THIRD
TIMEOUT = 5
SPREAD = 0.03
SOURCES = 3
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
        except (KeyError, IndexError, TypeError, ValueError, OverflowError):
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


def positive(value):
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def invalid(value) -> bool:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return False
    except OverflowError:
        return True
    return not (math.isfinite(price) and price >= 0)


def usdt_quoted(last_by_symbol: dict, separator: str) -> dict[str, float]:
    prices = {}
    for code in PAIRS:
        if code == "usdt":
            continue
        price = positive(last_by_symbol.get(f"{code.upper()}{separator}USDT"))
        if price:
            prices[code] = price
    return prices


def last_by_key(items, key: str) -> dict:
    return {t[key]: t["last"] for t in items if isinstance(t, dict) and key in t and "last" in t}


def parse_second(payload) -> dict[str, float]:
    try:
        return usdt_quoted(last_by_key(payload["data"]["ticker"], "symbol"), "-")
    except (KeyError, TypeError):
        return {}


def parse_third(payload) -> dict[str, float]:
    try:
        return usdt_quoted(last_by_key(payload, "currency_pair"), "_")
    except TypeError:
        return {}


def get_json(session, url: str, timeout: float):
    try:
        r = session.get(url, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError):
        return None


def primary_prices(session, deadline: float) -> dict[str, float]:
    batch = get_payload(session, ",".join(pair for pair, _ in PAIRS.values()), max(deadline - time.monotonic(), 0))
    prices = parse(batch)
    if not prices and unknown_pair(batch):
        for pair, _ in PAIRS.values():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            prices.update(parse(get_payload(session, pair, remaining)))
    return prices


def combine(values: list[float], primary: float | None) -> float | None:
    if len(values) == 2:
        if abs(values[0] - values[1]) > SPREAD * min(values):
            return primary
        return statistics.fmean(values)
    return statistics.median(values) if values else None


def merge(primary: dict[str, float], second: dict[str, float], third: dict[str, float]) -> dict[str, float]:
    rate = primary.get("usdt", 1.0)
    prices = {}
    for code in PAIRS:
        values = [
            primary.get(code),
            second.get(code) and second[code] * rate,
            third.get(code) and third[code] * rate,
        ]
        price = combine([v for v in values if v], primary.get(code))
        if price and math.isfinite(price):
            prices[code] = price
    return prices


def keeping_stats(payload, parse_prices, parser: str, stats, slot: int):
    if stats is not None:
        import crypto_markets
        stats[slot].update(getattr(crypto_markets, parser)(payload))
    return parse_prices(payload)


def fetch(session, stats: tuple[dict, dict] | None = None) -> dict[str, float]:
    deadline = time.monotonic() + TIMEOUT

    def remaining():
        return max(deadline - time.monotonic(), 0.05)

    jobs = (
        lambda: primary_prices(session, deadline),
        lambda: keeping_stats(get_json(session, SECOND_URL, remaining()), parse_second, "parse_second", stats, 0),
        lambda: keeping_stats(get_json(session, THIRD_URL, remaining()), parse_third, "parse_third", stats, 1),
    )
    pool = ThreadPoolExecutor(max_workers=SOURCES)
    futures = [pool.submit(job) for job in jobs]
    wait(futures, timeout=max(deadline - time.monotonic(), 0))
    pool.shutdown(wait=False, cancel_futures=True)
    results = [f.result() if f.done() and not f.exception() else {} for f in futures]
    prices = merge(*results)
    if not prices:
        print("usd-ticker: unavailable", file=sys.stderr)
    else:
        print(f"usd-ticker: {sum(1 for r in results if r)}/{SOURCES} sources, {len(prices)} codes", file=sys.stderr)
    return prices


def rate_row(ins: dict, **values) -> dict:
    return {
        "code": ins["code"], "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"],
        "buy": None, "sell": None, "price": None,
        "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"], "computed": False,
        "buyRaw": None, "sellRaw": None, **values,
    }


def new_rows(prices: dict[str, float], instruments: list[dict], taken: set[str] | None = None) -> list[dict]:
    rows = []
    for ins in instruments:
        code = ins["code"]
        fallback = code == "btc" and taken is not None and code not in taken
        if ins["kind"] != "crypto" or ins["quote"] != "usd" or (ins.get("bonbast_key") and not fallback) \
                or code not in prices:
            continue
        rows.append(rate_row(ins, price=prices[code]))
    return rows


def annotate(rates: list[dict], prices: dict[str, float]) -> list[dict]:
    usdt = next((r.get("price") for r in rates if r["code"] == "usdt" and r.get("quote") == "toman"), None)
    for r in rates:
        if r["kind"] != "crypto" or r["code"] not in prices:
            continue
        r["usdPrice"] = prices[r["code"]]
        if r["quote"] == "usd" and usdt and math.isfinite(prices[r["code"]] * usdt):
            r["tomanPrice"] = float(round(prices[r["code"]] * usdt))
    return rates
