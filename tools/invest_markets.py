from __future__ import annotations

import json
import math
import os
import time
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import endpoints
import gheymat_markets as mk
from times import iso, parsed

DOCUMENT, SWITCH = mk.INVEST_MARKETS, "INVEST_MARKETS_SHOW"
STATE_FILE = "invest_markets_state.json"
EVENTS_FILE = Path(__file__).resolve().parent / "invest_events.json"
INTERVALS = {"gold": 900, "forex": 3600, "forex_all": 86400, "fear_greed": 3600, "candles": 900}
ALL_RATES_BYTES = 20_000_000
FETCH_SECONDS = 5
KEPT_DAYS = 400
METAL_MAX_AGE = timedelta(days=4)
ENERGY_MAX_AGE = timedelta(days=14)
FOREX_MAX_AGE = timedelta(days=7)
MOOD_MAX_AGE = timedelta(hours=48)
NEW_YORK = ZoneInfo("America/New_York")
CLOSED_DAYS = {(1, 1), (12, 25)}
CLOSING_HOUR, REOPENING_HOUR = 17, 18
CLOCK_SKEW = timedelta(hours=1)
GOLD_FETCH_AGE = timedelta(hours=2)
GOLD_RANGE = (500, 20000)
GOLD_AGREEMENT = 0.015
DECIMALS = {"gold": 2, "silver": 3, "platinum": 2, "palladium": 2, "copper": 4, "brent": 2, "wti": 2, "natgas": 3,
            "eurusd": 4, "gbpusd": 4, "usdjpy": 2, "gbpjpy": 2}
CANDLE_CODES = {"gold": "xyz:GOLD", "silver": "xyz:SILVER", "platinum": "xyz:PLATINUM", "palladium": "xyz:PALLADIUM",
                "copper": "xyz:COPPER", "brent": "xyz:BRENTOIL", "wti": "xyz:CL", "natgas": "xyz:NATGAS",
                "eurusd": "xyz:EUR", "gbpusd": "xyz:GBP", "usdjpy": "xyz:JPY"}
CANDLE_COUNTS = {"1h": 168, "1d": KEPT_DAYS}
CANDLE_SECONDS = {"1h": 3600, "1d": 86400}
CANDLE_MAX_AGE = timedelta(days=4)
CANDLE_GROUPS = {"copper": "metals", "brent": "energy", "wti": "energy", "natgas": "energy"}
CANDLE_RANGES = {"copper": (1, 30), "brent": (5, 400), "wti": (5, 400), "natgas": (0.5, 50)}
CANDLE_AGREEMENT = 0.05
SHOWN_DAYS = 60
CURRENCIES = ("USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD")
PAIRS = {"eurusd": ("EUR", "USD"), "gbpusd": ("GBP", "USD"), "usdjpy": ("USD", "JPY"), "gbpjpy": ("GBP", "JPY")}
CREDITS = {
    **mk.CREDITS,
    "forex": {"en": "Calculated from European Central Bank euro reference rates",
              "fa": "محاسبه‌شده از نرخ‌های مرجع یوروی بانک مرکزی اروپا",
              "url": "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/"},
    "fear_greed": {"en": "Alternative.me", "fa": "Alternative.me",
                   "url": "https://alternative.me/crypto/fear-and-greed-index/"},
    "fed": {"en": "US Federal Reserve", "fa": "بانک مرکزی آمریکا",
            "url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"},
    "ecb": {"en": "European Central Bank", "fa": "بانک مرکزی اروپا", "url": "https://www.ecb.europa.eu/press/calendars/"},
    "candles": {"en": "Hyperliquid (trade.xyz markets), contract prices", "fa": "هایپرلیکویید (بازارهای trade.xyz)، قیمت قرارداد",
                "url": "https://trade.xyz/"},
    "bls": {"en": "US Bureau of Labor Statistics", "fa": "اداره آمار کار آمریکا", "url": "https://www.bls.gov/schedule/"},
}


def fetch_gold(session) -> dict:
    response = session.get(endpoints.METAL_PRICE.format("XAU"), timeout=mk.TIMEOUT)
    response.raise_for_status()
    found = response.json()
    price = float(found["price"])
    if found["symbol"] != "XAU" or found["currency"] != "USD" or not GOLD_RANGE[0] <= price <= GOLD_RANGE[1]:
        raise ValueError("bad quote")
    return {"price": price, "asOf": iso(parsed(found["updatedAt"]))}


def fetch_forex(session, url: str = endpoints.EURO_RATES, limit: int | None = None) -> list:
    page = mk.download(session, url, limit)
    if "<!DOCTYPE" in page or "<!ENTITY" in page:
        raise ValueError("unexpected markup")
    days = {}
    for node in ET.fromstring(page.encode("utf-8")).iter():
        if "time" not in node.attrib:
            continue
        rates = {"EUR": 1.0, **{c.attrib["currency"]: float(c.attrib["rate"]) for c in node}}
        if all(math.isfinite(rates.get(c, 0)) and rates.get(c, 0) > 0 for c in CURRENCIES):
            days[date.fromisoformat(node.attrib["time"]).isoformat()] = {c: rates[c] for c in CURRENCIES}
    if len(days) < 2:
        raise ValueError("too few days")
    return sorted(days.items())


def fetch_all_forex(session) -> list:
    return fetch_forex(session, endpoints.EURO_RATES_ALL, ALL_RATES_BYTES)


def kept_days(old: list | None, new: list) -> list:
    return [list(pair) for pair in sorted({**dict(old or []), **dict(new)}.items())[-KEPT_DAYS:]]


def fetch_fear_greed(session) -> dict:
    response = session.get(endpoints.CRYPTO_MOOD, timeout=mk.TIMEOUT)
    response.raise_for_status()
    today, before = response.json()["data"][:2]
    value, yesterday = int(today["value"]), int(before["value"])
    if not (0 <= value <= 100 and 0 <= yesterday <= 100):
        raise ValueError("bad index")
    at, earlier = (datetime.fromtimestamp(int(row["timestamp"]), UTC) for row in (today, before))
    return {"value": value, **({"yesterday": yesterday} if (at.date() - earlier.date()).days == 1 else {}), "at": iso(at)}


def fetch_candles(session, coin: str, frame: str, now: float) -> list:
    start = int(now) - CANDLE_COUNTS[frame] * CANDLE_SECONDS[frame]
    ask = {"type": "candleSnapshot", "req": {"coin": coin, "interval": frame, "startTime": start * 1000, "endTime": int(now) * 1000}}
    response = session.post(endpoints.MARKET_CANDLES, json=ask, timeout=mk.TIMEOUT)
    response.raise_for_status()
    rows = [[int(row["t"]) // 1000, *(float(row[key]) for key in "ohlcv")] for row in response.json()]
    if not rows or not all(math.isfinite(value) and value > 0 for row in rows for value in row[1:5]) \
            or not all(math.isfinite(row[5]) and row[5] >= 0 for row in rows):
        raise ValueError("bad candles")
    return sorted(rows)[-CANDLE_COUNTS[frame]:]


def recent(stamp: str, moment: datetime, limit: timedelta) -> bool:
    return -CLOCK_SKEW <= moment - parsed(stamp) <= limit


def shut(day: date) -> bool:
    return day.weekday() >= 5 or (day.month, day.day) in CLOSED_DAYS


def open_day(day: date) -> date:
    while shut(day):
        day -= timedelta(days=1)
    return day


def session_day(stamp: str) -> date:
    return open_day(date.fromisoformat(stamp[:10]))


def session_before(day: date) -> date:
    return open_day(day - timedelta(days=1))


def traded_at(stamp: str) -> str:
    local = parsed(stamp).astimezone(NEW_YORK)
    day = local.date() + timedelta(days=local.hour >= REOPENING_HOUR)
    if not shut(day):
        return stamp
    last = open_day(day)
    return iso(datetime(last.year, last.month, last.day, CLOSING_HOUR, tzinfo=NEW_YORK))


def first_seen(state: dict, code: str, price: float, stamp: str) -> str:
    seen = state.setdefault("seen", {})
    last = seen.get(code)
    if last and last[0] == price:
        return last[1]
    at = traded_at(stamp)
    seen[code] = [price, at]
    return at


def stamped_gold(state: dict, quote: dict, now: float) -> dict:
    return {**quote, "asOf": first_seen(state, "gold", quote["price"], quote["asOf"]),
            "fetched": iso(datetime.fromtimestamp(now, UTC))}


def refresh(session, state: dict, save, now: float, log) -> None:
    tried = state.setdefault("tried", {})
    fetchers = {"gold": fetch_gold, "forex": fetch_forex, "fear_greed": fetch_fear_greed,
                **({"forex_all": fetch_all_forex} if len(state.get("forex") or []) < KEPT_DAYS else {})}
    jobs = {name: (lambda fetch=fetch: fetch(session)) for name, fetch in fetchers.items()
            if not 0 <= now - tried.get(name, 0) < INTERVALS[name]}
    tried.update(dict.fromkeys(jobs, now))
    if not 0 <= now - tried.get("candles", 0) < INTERVALS["candles"]:
        tried["candles"] = now
        jobs |= {(ident, frame): (lambda coin=coin, frame=frame: fetch_candles(session, coin, frame, now))
                 for ident, coin in CANDLE_CODES.items() for frame in CANDLE_COUNTS}
    save()
    missing = set()
    for name, (value, error) in mk.run_all(jobs, time.monotonic() + FETCH_SECONDS).items():
        if isinstance(name, tuple) and error is None:
            state.setdefault("candles", {}).setdefault(name[0], {}).update({name[1]: value, f"{name[1]}_at": now})
        elif isinstance(name, tuple):
            missing.add(name[0])
        elif error is None and name == "gold" and parsed(value["asOf"]) - datetime.fromtimestamp(now, UTC) > CLOCK_SKEW:
            log(f"invest markets: {name} unavailable (future quote)")
        elif error is None and name in ("forex", "forex_all"):
            state["forex"] = kept_days(state.get("forex"), value)
        elif error is None:
            state[name] = stamped_gold(state, value, now) if name == "gold" else value
        else:
            log(f"invest markets: {name} unavailable ({type(error).__name__})")
    if missing:
        log(f"invest markets: candles unavailable for {len(missing)} markets")


def market(ident: str, group: str, kind: str, price: float, price_at: str, credit: str, previous: float | None,
           points: list) -> dict:
    places = DECIMALS[ident]
    daily = {"t": [f"{day}T00:00:00Z" for day, _ in points], "c": [round(close, places) for _, close in points]}
    return {"id": ident, "group": group, "kind": kind, "price": round(price, places), "price_at": price_at,
            "decimals": places, **({"change_percent": round(100 * (price / previous - 1), 2)} if previous else {}),
            **({"daily": daily} if len(points) >= 2 else {}), "credit": credit}


def closed(closes: dict, price_at: str) -> tuple[float | None, list]:
    day = session_day(price_at)
    points = sorted((d, v) for d, v in closes.items() if date.fromisoformat(d) < day and not shut(date.fromisoformat(d)))
    points = points[-KEPT_DAYS:]
    if points and points[-1][0] == session_before(day).isoformat():
        return points[-1][1], points
    return None, points


def gold_market(state: dict, load, moment: datetime) -> list[dict]:
    quote = state.get("gold")
    if not quote or not recent(quote["asOf"], moment, METAL_MAX_AGE):
        return []
    ours = next((r.get("price") for r in (load("v1/latest") or {}).get("rates", []) if r.get("code") == "ounce"), None)
    previous, points = None, []
    if ours and abs(ours / quote["price"] - 1) <= GOLD_AGREEMENT:
        history = (load("v1/history/ounce") or {}).get("points", [])
        closes = {p["date"]: p["price"] for p in history if GOLD_RANGE[0] <= p.get("price", 0) <= GOLD_RANGE[1]}
        last, points = closed(closes, quote["asOf"])
        fetched = "fetched" in quote and recent(quote["fetched"], moment, GOLD_FETCH_AGE)
        previous = last * quote["price"] / ours if last and fetched else None
    return [market("gold", "metals", "spot", quote["price"], quote["asOf"], "metals", previous, points)]


def metal_rows(load) -> list[dict]:
    return (mk.group_of(load(mk.MARKETS), "metals") or {}).get("rows", [])


def restore_closes(state: dict, load) -> None:
    if state.get("closes"):
        return
    found = {}
    for row in (load(DOCUMENT) or {}).get("markets", []):
        if row["id"] in mk.METALS and row["credit"] != "candles" and "chart_credit" not in row:
            daily = row.get("daily", {"t": [], "c": []})
            stamps, prices = [*daily["t"], row["price_at"]], [*daily["c"], row["price"]]
            found[row["id"]] = {stamp[:10]: price for stamp, price in zip(stamps, prices)}
    if found:
        state["closes"] = found


def record_closes(state: dict, load, save, moment: datetime) -> None:
    rows = [row for row in metal_rows(load) if parsed(row["asOf"]) - moment <= CLOCK_SKEW]
    for row in rows:
        closes = state.setdefault("closes", {}).setdefault(row["code"], {})
        closes[first_seen(state, row["code"], row["price"], row["asOf"])[:10]] = row["price"]
        for day in sorted(closes)[:-KEPT_DAYS]:
            del closes[day]
    if rows:
        save()


def metal_markets(state: dict, load, moment: datetime) -> list[dict]:
    found = []
    for row in metal_rows(load):
        price, at = state.get("seen", {}).get(row["code"], (None, None))
        if price == row["price"] and recent(at, moment, METAL_MAX_AGE):
            previous, points = closed(state.get("closes", {}).get(row["code"], {}), at)
            if not points and row["asOf"][:10] == at[:10]:
                previous = row.get("previous")
            found.append(market(row["code"], "metals", "spot", price, at, "metals", previous, points))
    return found


def energy_markets(official: dict, load, moment: datetime) -> list[dict]:
    found = []
    series = official.get("series", {})
    for row in (mk.official_energy(official, load(mk.MARKETS)) or {}).get("rows", []):
        if not recent(row["asOf"], moment, ENERGY_MAX_AGE):
            continue
        points = [p for p in series.get(row["code"], []) if p[0] <= row["asOf"][:10]][-KEPT_DAYS:]
        if not points or points[-1][0] != row["asOf"][:10]:
            points = []
        previous = points[-2][1] if len(points) >= 2 else None
        found.append(market(row["code"], "energy", "spot", row["price"], row["asOf"], "energy", previous, points))
    return found


def published_at(day: str) -> str:
    return iso(datetime.fromisoformat(f"{day}T16:00").replace(tzinfo=ZoneInfo("Europe/Berlin")))


def cross(rates: dict, base: str, quote: str) -> float:
    return rates[quote] / rates[base]


def recent_days(state: dict, moment: datetime) -> list:
    days = state.get("forex") or []
    return days if days and recent(published_at(days[-1][0]), moment, FOREX_MAX_AGE) else []


def forex_markets(state: dict, moment: datetime) -> list[dict]:
    days = recent_days(state, moment)
    if not days:
        return []
    found = []
    for ident, (base, quote) in PAIRS.items():
        points = [(day, cross(rates, base, quote)) for day, rates in days]
        found.append(market(ident, "forex", "forex", points[-1][1], published_at(days[-1][0]), "forex",
                            points[-2][1], points))
    return found


def strength(state: dict, moment: datetime) -> list[dict]:
    days = recent_days(state, moment)
    if not days:
        return []
    (_, before), (_, after) = days[-2:]
    rows = []
    for code in CURRENCIES:
        moves = [100 * (cross(after, code, other) / cross(before, code, other) - 1)
                 for other in CURRENCIES if other != code]
        rows.append({"code": code, "change_percent": round(sum(moves) / len(moves), 2)})
    return sorted(rows, key=lambda r: r["change_percent"], reverse=True)


def fear_greed(state: dict, moment: datetime) -> dict | None:
    found = state.get("fear_greed")
    return {**found, "credit": "fear_greed"} if found and recent(found["at"], moment, MOOD_MAX_AGE) else None


def events(moment: datetime) -> list[dict]:
    found = []
    for row in json.loads(EVENTS_FILE.read_text(encoding="utf-8"))["events"]:
        at = datetime.fromisoformat(f"{row['date']}T{row['time']}").replace(tzinfo=ZoneInfo(row["tz"]))
        if at > moment:
            found.append({"id": row["id"], "at": iso(at), "all_day": False, "category": row["category"],
                          "title": row["title"], "credit": row["credit"]})
    return sorted(found, key=lambda e: e["at"])


def stamp(seconds: float) -> str:
    return iso(datetime.fromtimestamp(seconds, UTC))


def hours_of(found: dict, moment: datetime) -> tuple[list, str | None]:
    hours = found.get("1h") or []
    if not hours:
        return [], None
    at = stamp(min(found["1h_at"], hours[-1][0] + CANDLE_SECONDS["1h"]))
    return (hours, at) if recent(at, moment, CANDLE_MAX_AGE) else ([], None)


def closed_days(found: dict, before: date) -> list:
    done = found.get("1d_at", 0)
    return [row for row in found.get("1d") or []
            if row[0] + CANDLE_SECONDS["1d"] <= done and (day := date.fromisoformat(stamp(row[0])[:10])) < before and not shut(day)]


def candle_market(found: dict, ident: str, moment: datetime) -> dict | None:
    hours, at = hours_of(found, moment)
    low, high = CANDLE_RANGES[ident]
    if not hours or not low <= hours[-1][4] <= high:
        return None
    today = parsed(at).date()
    points = [(stamp(row[0])[:10], row[4]) for row in closed_days(found, today)]
    last = open_day(today - timedelta(days=1)).isoformat()
    previous = points[-1][1] if points and points[-1][0] == last else None
    return market(ident, CANDLE_GROUPS[ident], "futures", hours[-1][4], at, "candles", previous, points)


def frames_of(ident: str, hours: list, days: list) -> list[dict]:
    places = DECIMALS[ident]
    return [{"frame": name, "t": [stamp(row[0]) for row in rows],
             **{key: [round(row[i], 2 if key == "v" else places) for row in rows] for i, key in enumerate("ohlcv", 1)}}
            for name, rows in (("1h", hours), ("1d", days[-SHOWN_DAYS:])) if rows]


def daily_of(*rows: dict) -> dict:
    points = sorted({t: c for row in rows for t, c in zip(*(row.get("daily") or {"t": [], "c": []}).values())}.items())[-KEPT_DAYS:]
    return {"daily": {"t": [t for t, _ in points], "c": [c for _, c in points]}} if len(points) >= 2 else {}


def charted(row: dict, older: dict, found: dict, hours: list, before: date) -> dict:
    days = closed_days(found, before)
    ours = {"daily": {"t": [f"{stamp(r[0])[:10]}T00:00:00Z" for r in days], "c": [round(r[4], DECIMALS[row["id"]]) for r in days]}}
    kept = {key: value for key, value in row.items() if key != "daily"}
    return {**kept, **daily_of(older, ours, row), "frames": frames_of(row["id"], hours, days)}


def with_candles(markets: list[dict], state: dict, moment: datetime) -> list[dict]:
    rows, found = {row["id"]: row for row in markets}, []
    for ident in DECIMALS:
        row, candles = rows.get(ident), state.get("candles", {}).get(ident, {})
        hours, _ = hours_of(candles, moment)
        fresh = candle_market(candles, ident, moment) if ident in CANDLE_GROUPS else None
        if fresh and (row is None or parsed(row["price_at"]) < parsed(fresh["price_at"])):
            row = {**charted(fresh, row or {}, candles, hours, parsed(fresh["price_at"]).date()),
                   **({"chart_credit": row["credit"]} if row and "daily" in row else {})}
        elif row and hours and ident not in CANDLE_GROUPS and abs(hours[-1][4] / row["price"] - 1) <= CANDLE_AGREEMENT:
            row = {**charted(row, {}, candles, hours, session_day(row["price_at"])), "chart_credit": "candles"}
        if row:
            found.append(row)
    return found


def section(name: str, build, empty, log):
    try:
        return build()
    except Exception as e:
        log(f"invest markets: {name} skipped ({type(e).__name__})")
        return empty


def document(state: dict, official: dict, load, moment: datetime, log) -> dict:
    builders = {"gold": lambda: gold_market(state, load, moment),
                "metals": lambda: metal_markets(state, load, moment),
                "energy": lambda: energy_markets(official, load, moment),
                "forex": lambda: forex_markets(state, moment)}
    markets = [row for name, build in builders.items() for row in section(name, build, [], log)]
    markets = section("candles", lambda: with_candles(markets, state, moment), markets, log)
    mood = section("fear_greed", lambda: fear_greed(state, moment), None, log)
    calendar = section("events", lambda: events(moment), [], log)
    used = {row["credit"] for row in [*markets, *calendar, *([mood] if mood else [])]}
    used |= {row["chart_credit"] for row in markets if "chart_credit" in row}
    strong = section("strength", lambda: strength(state, moment), [], log)
    return {"markets": markets, "currency_strength": strong,
            **({"currency_strength_at": published_at(state["forex"][-1][0])} if strong else {}),
            **({"fear_greed": mood} if mood else {}), "events": calendar,
            "credits": {key: value for key, value in CREDITS.items() if key in used}}


def publish(out: Path, state_dir, load, write, sealer, env=None, session=None, now: float | None = None,
            log=print) -> None:
    env = os.environ if env is None else env
    path = Path(state_dir) / STATE_FILE if state_dir else None
    state = mk.read_state(path)
    save = mk.saver(path, state)
    now = time.time() if now is None else now
    moment = datetime.fromtimestamp(now, UTC)
    section("restore", lambda: restore_closes(state, load), None, log)
    section("closes", lambda: record_closes(state, load, save, moment), None, log)
    if env.get(SWITCH) != "on":
        for name in (DOCUMENT, *([sealer.opaque_path(DOCUMENT)] if sealer else [])):
            (out / name).unlink(missing_ok=True)
        return
    official = mk.read_state(Path(state_dir) / mk.STATE_FILE if state_dir else None)

    refresh(session or requests.Session(), state, save, now, log)
    body = document(state, official, load, moment, log)
    save()
    old = load(DOCUMENT) or {}
    if body != {key: value for key, value in old.items() if key != "generated_at"}:
        write(DOCUMENT, {"generated_at": iso(moment), **body})
        log(f"invest markets: {len(body['markets'])} markets, {len(body['events'])} events")
