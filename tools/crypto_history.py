from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from statistics import median

import requests
import endpoints
import rebuild_long_history

PAIRS = {"btc": "XBTUSD", "eth": "ETHUSD", "xrp": "XRPUSD", "bch": "BCHUSD", "ltc": "LTCUSD", "usdt": "USDTUSD",
         "sol": "SOLUSD", "doge": "DOGEUSD", "ton": "TONUSD", "trx": "TRXUSD", "ada": "ADAUSD", "link": "LINKUSD",
         "dot": "DOTUSD", "avax": "AVAXUSD", "atom": "ATOMUSD", "xlm": "XLMUSD", "sui": "SUIUSD",
         "hype": "HYPEUSD",
         "zec": "ZECUSD",
         "xmr": "XMRUSD",
         "wbt": "WBTUSD",
         "cc": "CCUSD",
         "near": "NEARUSD",
         "uni": "UNIUSD",
         "hbar": "HBARUSD",
         "shib": "SHIBUSD",
         "tao": "TAOUSD",
         "cro": "CROUSD",
         "okb": "OKBUSD",
         "qnt": "QNTUSD",
         "pepe": "PEPEUSD",
         "aave": "AAVEUSD",
         "jst": "JSTUSD",
         "vvv": "VVVUSD",
         "sky": "SKYUSD",
         "ondo": "ONDOUSD",
         "morpho": "MORPHOUSD",
         "bgb": "BGBUSD",
         "algo": "ALGOUSD",
         "pump": "PUMPUSD",
         "pieverse": "PIEVERSEUSD",
         "icp": "ICPUSD",
         "wld": "WLDUSD",
         "etc": "ETCUSD",
         "arb": "ARBUSD",
         "mnt": "MNTUSD",
         "aster": "ASTERUSD",
         "pol": "POLUSD",
         "jup": "JUPUSD"}
OKX_IDS = {"bnb": "BNB-USDT"}
DAY, WEEK = 1440, 10080
OKX_PAGES = 10
FRESH_DAYS = 1
DEEP_DAYS = 1500
SPLICE_TOLERANCE = 0.03
DEEP_PER_RUN = 5
DEEP_FAILURES = 2
FALLBACK_PER_RUN = 3
LIVE_TOLERANCE = 0.15


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def parse_kraken(payload) -> list[tuple[str, float]]:
    try:
        if payload.get("error"):
            return []
        rows = next(v for k, v in payload["result"].items() if k != "last")
        out = [(_date(r[0]), float(r[4])) for r in rows]
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError, IndexError, OverflowError, OSError):
        return []
    return [p for p in out if p[1] > 0]


def parse_okx(payload) -> list[tuple[str, float]]:
    try:
        rows = payload["data"]
        out = [(_date(int(r[0]) / 1000), float(r[4])) for r in rows if str(r[8]) == "1"]
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, OSError):
        return []
    return [p for p in out if p[1] > 0]


def parse_deep(payload) -> list[tuple[str, float]] | None:
    try:
        if payload["code"] == "400100" and "Unsupported trading pair" in str(payload.get("msg")):
            return []
        if payload["code"] != "200000":
            return None
        out = [(_date(int(r[0])), float(r[2])) for r in payload["data"]]
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, OSError):
        return None
    return sorted(p for p in out if p[1] > 0)


def usd_close(daily: dict, date: str):
    pair = daily.get("codes", {}).get("usd", {}).get(date)
    if not pair:
        return None
    buy, sell = pair
    return sell if sell is not None else buy


def to_points(rows, quote: str, daily: dict, today: str) -> list[dict]:
    points = {}
    for date, close in rows:
        if date >= today:
            continue
        if quote == "usd":
            price = round(close, 2) if close >= 1 else float(f"{close:.6g}")
        else:
            rate = usd_close(daily, date)
            if not rate:
                continue
            price = float(round(close * rate))
        points[date] = {"date": date, "price": price, "buy": None, "sell": None}
    return [points[d] for d in sorted(points)]


def weekly_points(rows, quote: str, daily: dict, before: str) -> list[dict]:
    dated = [((datetime.fromisoformat(d).date() + timedelta(days=6)).isoformat(), c) for d, c in rows]
    pts = to_points(dated, quote, daily, "9999-12-31")
    return [{"date": p["date"], "price": p["price"]} for p in pts if p["date"] < before]


def merge_points(existing, new) -> list[dict]:
    merged = {p["date"]: p for p in new}
    merged.update({p["date"]: p for p in existing or [] if isinstance(p, dict) and "date" in p})
    return [merged[d] for d in sorted(merged)]


def sharpen(existing, new) -> list[dict]:
    precise = {p["date"]: p["price"] for p in new}

    def better(point):
        price = precise.get(point["date"])
        if price is not None and price < 1 and point["price"] == round(price, 6):
            return {**point, "price": price}
        return point

    return [better(p) for p in existing]


def long_document(code: str, coarse: list[dict], old, first_daily: dict) -> dict:
    rebuild = rebuild_long_history.enabled()
    if rebuild:
        points = [{"basis": "observed", "confidence": "unverified", **p} for p in coarse]
    else:
        points = [{"date": p["date"], "price": p["price"]} for p in coarse]
    doc = {"code": code, "days": len(points), "points": points, "source": "coarse-archive"}
    if rebuild:
        derived = (old or {}).get("derived") or []
        doc |= {"derived": derived, "gaps": rebuild_long_history.gaps(code, points + derived + [first_daily])}
    return doc


def agrees(points, deeper) -> bool:
    known = {p["date"]: p["price"] for p in points}
    gaps = [abs(p["price"] / known[p["date"]] - 1) for p in deeper if known.get(p["date"])]
    return bool(gaps) and median(gaps) <= SPLICE_TOLERANCE


def verified(old_points, points, days, live, today: str) -> bool:
    known = {p["date"] for p in old_points}
    if any(p["date"] in known for p in points):
        return agrees(old_points, points)
    if not live or not is_fresh({"points": points}, today):
        return False
    return abs(dict(days)[points[-1]["date"]] / live - 1) <= LIVE_TOLERANCE


def fetch_deep(session, code: str, today: str, pace: float):
    time.sleep(pace)
    end = int(datetime.fromisoformat(today).replace(tzinfo=timezone.utc).timestamp())
    params = {"type": "1day", "symbol": f"{code.upper()}-USDT", "startAt": end - DEEP_DAYS * 86400, "endAt": end}
    return parse_deep(_get(session, endpoints.CANDLES_DEEP, params))


def _get(session, url, params):
    try:
        r = session.get(url, params=params, timeout=20)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError):
        return None


def fetch_kraken(session, pair: str, interval: int, pace: float):
    time.sleep(pace)
    return parse_kraken(_get(session, endpoints.CANDLES_FIRST, {"pair": pair, "interval": interval}))


def fetch_okx(session, inst: str, pace: float):
    rows, after = [], None
    for _ in range(OKX_PAGES):
        time.sleep(pace)
        params = {"instId": inst, "bar": "1Dutc", "limit": 100}
        if after:
            params["after"] = after
        payload = _get(session, endpoints.CANDLES_SECOND, params)
        try:
            data = payload["data"]
            after = data[-1][0]
        except (KeyError, TypeError, IndexError):
            break
        rows += parse_okx(payload)
        if len(data) < 100:
            break
    return rows


def is_fresh(existing, today: str) -> bool:
    try:
        last = max(p["date"] for p in existing["points"])
    except (KeyError, TypeError, ValueError):
        return False
    return last >= (datetime.fromisoformat(today).date() - timedelta(days=FRESH_DAYS)).isoformat()


def write_long_history(load, write, code: str, coarse: list[dict], first: dict) -> None:
    old = load(f"v1/longhistory/{code}")
    merged = [p for p in merge_points((old or {}).get("points"), coarse) if p["date"] < first["date"]]
    if merged or old:
        write(f"v1/longhistory/{code}", long_document(code, merged, old, first))


def run(session, instruments, daily, load, write, today: str | None = None, pace: float = 0.5,
        live: dict | None = None, start: int = 0) -> int:
    today = today or datetime.now(timezone.utc).date().isoformat()
    written, deep_left, failures = 0, DEEP_PER_RUN, 0
    fallback_left = FALLBACK_PER_RUN
    coins = [i for i in instruments if i.get("kind") == "crypto" and (i["code"] in PAIRS or i["code"] in OKX_IDS)]
    first = start % len(coins) if coins else 0
    for inst in coins[first:] + coins[:first]:
        code, quote = inst["code"], inst["quote"]
        old = load(f"v1/history/{code}")
        deep = bool((old or {}).get("deep"))
        may_deepen = not deep and code != "usdt" and deep_left > 0 and failures < DEEP_FAILURES
        if is_fresh(old, today) and ("deep" in old or not may_deepen):
            continue
        weekly = []
        if code in PAIRS:
            days = fetch_kraken(session, PAIRS[code], DAY, pace)
            weekly = fetch_kraken(session, PAIRS[code], WEEK, pace)
        else:
            days = fetch_okx(session, OKX_IDS[code], pace)
        if not days and code in PAIRS and code != "usdt" and fallback_left > 0:
            fallback_left -= 1
            days = fetch_okx(session, f"{code.upper()}-USDT", pace)
            candidate = to_points(days, quote, daily, today)
            if not verified((old or {}).get("points") or [], candidate, days, (live or {}).get(code), today):
                continue
        points = to_points(days, quote, daily, today)
        if not points:
            continue
        points = merge_points(sharpen((old or {}).get("points") or [], points), points)
        if may_deepen:
            deep_left -= 1
            rows = fetch_deep(session, code, today, pace)
            deep = rows is not None
            failures = 0 if deep else failures + 1
            older = to_points(rows or [], quote, daily, today)
            if agrees(points, older):
                points = merge_points(points, older)
        doc = {"code": code, "days": len(points), "points": points}
        if may_deepen or "deep" in (old or {}) or code == "usdt":
            doc["deep"] = deep
        write(f"v1/history/{code}", doc)
        write_long_history(load, write, code, weekly_points(weekly, quote, daily, points[0]["date"]), points[0])
        written += 1
    return written
