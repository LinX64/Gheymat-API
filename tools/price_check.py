from __future__ import annotations

import math
import os
import threading
import time
from collections import Counter
from datetime import datetime
from itertools import groupby
from pathlib import Path
from statistics import median, quantiles

import requests

import cadence
import endpoints
import headline_log

FLAG = "GHEYMAT_PRICE_CHECK"
FILE_NAME = "price-check.bin"
INFO = b"price-check"
MAX_ROWS = 5000
MAX_AGE = 900
MAX_FACTOR = 2
TIMEOUT = (3, 4)
ROLLING = 20
MIN_BEFORE = 5
PURITY = 0.75
OUNCE_GRAMS = 31.1034768
CLOSE = 0.02


def number(value) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def usd_price(doc) -> float | None:
    bid, ask = number(doc["bids"][0][0]), number(doc["asks"][0][0])
    return (bid + ask) / 2 if bid and ask and bid <= ask else None


def pure_gram_share(doc) -> float | None:
    price = number(doc["price"])
    if price is None or doc["symbol"] != "XAU" or doc["currency"] != "USD":
        return None
    age = time.time() - datetime.fromisoformat(doc["updatedAt"].replace("Z", "+00:00")).timestamp()
    return price * PURITY / OUNCE_GRAMS if abs(age) <= MAX_AGE else None


def world_gold_open(at: float) -> bool:
    now = time.gmtime(at)
    return not 4 * 24 + 21 <= now.tm_wday * 24 + now.tm_hour < 6 * 24 + 23


USD = (endpoints.CHECK_USD, usd_price)
CHECKS = {"usd": (USD,), "gram": (USD, (endpoints.METAL_PRICE.format("XAU"), pure_gram_share))}


def fetch(http, code: str, found: dict) -> None:
    total = 1.0
    try:
        for url, read in CHECKS[code]:
            resp = http.get(url, timeout=TIMEOUT, allow_redirects=False)
            if resp.status_code != 200:
                found[code] = ("failed", None)
                return
            price = read(resp.json())
            if price is None:
                found[code] = ("bad", None)
                return
            total *= price
        found[code] = ("ok", total)
    except requests.RequestException:
        found[code] = ("failed", None)
    except Exception:
        found[code] = ("bad", None)


def start(env, http=requests, log=print) -> dict | None:
    setting = env.get(FLAG) or "off"
    if setting == "off":
        return None
    try:
        wanted = [code for code in CHECKS if code in setting.split(",")]
        if not wanted or not env.get("GHEYMAT_STATE_DIR") or not headline_log.state_keys(env, INFO):
            log("price check: not started")
            return None
        at = time.time()
        wanted = [code for code in wanted if code != "gram" or world_gold_open(at)]
        found: dict = {}
        for code in wanted:
            threading.Thread(target=fetch, args=(http, code, found), daemon=True).start()
        return {"at": at, "wanted": wanted, "found": found}
    except Exception as e:
        log(f"price check: not started ({type(e).__name__})")
        return None


def recent(stamp, at: float) -> bool:
    return bool(stamp) and at - datetime.fromisoformat(stamp).timestamp() <= MAX_AGE


def sample(at: float, ours: float | None, status: str, price: float | None) -> list:
    ratio = price / ours if price and ours else None
    if ours is None:
        status = "ours"
    elif status == "ok" and not 1 / MAX_FACTOR < ratio < MAX_FACTOR:
        status = "scale"
    return [int(at), status, ratio and round(ratio, 6), price and round(price, 2), ours]


def load(path: Path, keys) -> dict:
    try:
        return headline_log.read_sealed(path, keys)
    except FileNotFoundError:
        return {}
    except headline_log.LogError:
        os.replace(path, path.with_name(path.name + ".corrupt"))
        return {}


def finish(check: dict | None, rates: list, observed: dict, env, log=print) -> None:
    if check is None:
        return
    try:
        path, keys = Path(env["GHEYMAT_STATE_DIR"]) / FILE_NAME, headline_log.state_keys(env, INFO)
        ours = {r["code"]: number(r.get("sell") or r.get("price")) for r in rates
                if r["code"] in check["wanted"] and recent(observed.get(r["code"]), check["at"])}
        state = load(path, keys)
        for code in check["wanted"]:
            status, price = check["found"].get(code, ("late", None))
            row = sample(check["at"], ours.get(code), status, price)
            state[code] = [*state.get(code, []), row][-MAX_ROWS:]
        headline_log.write_sealed(path, keys, state)
    except Exception as e:
        log(f"price check: skipped ({type(e).__name__})")


def longest_run(values) -> int:
    return max((len(list(group)) for _, group in groupby(values)), default=0)


def summary(rows: list) -> dict:
    day = [r for r in rows if cadence.in_day_window(r[0])]
    good = [r for r in day if r[1] == "ok"]
    ratios = [r[2] for r in good]
    usual = median(ratios) if ratios else None
    close = sum(abs(ratio / usual - 1) <= CLOSE for ratio in ratios)
    measured = len(ratios) + sum(r[1] == "scale" for r in day)
    quarters = quantiles(ratios, n=4) if len(ratios) > 1 else None
    moves = [{"at": good[i][0], "deviation": ratios[i] / median(ratios[max(0, i - ROLLING):i]) - 1}
             for i in range(MIN_BEFORE, len(good))]
    return {
        "count": len(good),
        "rejected": dict(Counter(r[1] for r in day if r[1] != "ok")),
        "outsideHours": len(rows) - len(day),
        "first": good[0][0] if good else None,
        "last": good[-1][0] if good else None,
        "median": usual,
        "closeShare": close / measured if measured else None,
        "spread": quarters[2] - quarters[0] if quarters else None,
        "largest": max(moves, key=lambda m: abs(m["deviation"]), default=None),
        "longestUnchanged": longest_run(r[3] for r in good),
        "ourLongestUnchanged": longest_run(r[4] for r in good),
    }


def report(feed_dir, env, log) -> dict | None:
    try:
        state = headline_log.read_sealed(Path(feed_dir) / FILE_NAME, headline_log.state_keys(env, INFO))
        return {code: summary(rows) for code, rows in state.items()}
    except FileNotFoundError:
        return None
    except Exception as e:
        log(f"report: price check failed ({type(e).__name__})")
        return None
