from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from operator import itemgetter
from pathlib import Path

import requests

import day_record as dr
from suggestion_facts import atr, ema, rsi
from suggestion_market import decimals
from suggestion_score import DAY, HOUR, OPEN_STATES, RULES, SCORE, end_of, gate, score, summary, whole_hour

INFO = b"suggestion-record"
ARTIFACT, CLAIM = "suggestion-record", "suggestion-claim"
REQUIRED = frozenset({"day", "made", "engine", "previous", "markets", "candles", "baselines", "looks", "withdrawn", "cost"})
KEEP_COPIES = 3
BRANCH = "master"
OUT = Path(".suggestion-out")
FIRST_HOURS = 48
ASKED = ("idea", "none", "dropped", "no answer")
BASELINES = ("trend", "bounce")
ZONE_ATR, RISK_ATR, REWARD_ATR = 0.1, 1.5, 3.5
RSI_LOW, RSI_HIGH = 35, 65
PAST_DAYS = 200


def stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat()


def day_of(moment: float) -> str:
    return stamp(moment)[:10]


def own_items(hub: dr.GitHub, name: str) -> list[dict]:
    items = hub.get("/actions/artifacts", name=name, per_page=100).json()["artifacts"]
    own = [i for i in items if i["workflow_run"]["head_repository_id"] == i["workflow_run"]["repository_id"]
           and i["workflow_run"]["head_branch"] == BRANCH]
    return sorted(own, key=itemgetter("created_at"))


def unbroken(files: dict[str, bytes], records: list[dict]) -> bool:
    before = None
    for body in records:
        if body["previous"] != before:
            return False
        before = hashlib.sha256(files[body["day"]]).hexdigest()
    return True


def loaded(hub: dr.GitHub, keys) -> tuple[dict[str, bytes], list[dict]]:
    items = own_items(hub, ARTIFACT)
    fresh = [i for i in items if not i["expired"]][-KEEP_COPIES:]
    if items and not fresh:
        raise dr.NotReady("the stored days have expired")
    files: dict[str, bytes] = {}
    try:
        for item in fresh:
            for name, raw in dr.downloaded(hub, item["archive_download_url"]).items():
                if match := dr.MEMBER.fullmatch(name):
                    files.setdefault(match[1], raw)
        records = [dr.opened(files[day], keys, REQUIRED) for day in sorted(files)]
    except Exception as e:
        raise dr.NotReady(f"stored days cannot be read ({type(e).__name__})") from e
    if [r["day"] for r in records] != sorted(files) or not unbroken(files, records):
        raise dr.NotReady("stored days do not follow each other")
    return files, records


def claims(hub: dr.GitHub) -> list[str]:
    try:
        return [i["created_at"][:10] for i in own_items(hub, CLAIM)]
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        raise dr.NotReady(f"claims cannot be read ({type(e).__name__})") from e


def spent(records: list[dict], claimed: list[str], today: str, worst_day: float) -> float:
    costs = {r["day"]: r["cost"] for r in records if r["day"][:7] == today[:7]}
    lost = sum(claimed.count(day) - (day in costs or day == today) for day in set(claimed) if day[:7] == today[:7])
    return sum(costs.values()) + lost * worst_day


def known_candles(records: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for body in records:
        for market, rows in body["candles"].items():
            kept = out.setdefault(market, {})
            for t, row in rows.items():
                kept.setdefault(int(t), tuple(row))
    return out


def new_candles(hours: dict, known: dict) -> dict:
    if not hours:
        return {}
    end = end_of(hours)
    if not known:
        return {t: c for t, c in hours.items() if t >= end - FIRST_HOURS * HOUR}
    last, patient = max(known), end_of(known) - SCORE["gap_hours"] * HOUR
    return {t: c for t, c in hours.items() if t > last or (t not in known and patient < t + HOUR and t > min(known))}


def ideas_of(records: list[dict]) -> list[dict]:
    return [{**found["idea"], "day": body["day"], "said": found["said"]}
            for body in records for found in body["markets"].values() if found["outcome"] == "idea"]


def tracked(ideas: list[dict], candles: dict) -> dict:
    results = [score(idea, candles.get(idea["market"], {})) for idea in ideas]
    return {"ideas": ideas, "results": results, "summary": summary(ideas, results)}


def busy(track: dict) -> set[str]:
    return {i["market"] for i, r in zip(track["ideas"], track["results"]) if r["state"] in OPEN_STATES}


def baseline_track(records: list[dict], name: str, candles: dict) -> dict:
    return tracked([i for body in records for i in body["baselines"] if i["name"] == name], candles)


def slots_of(records: list[dict]) -> dict[str, list[float]]:
    return {market: [body["made"] for body in records if body["markets"].get(market, {}).get("outcome") in ASKED]
            for market in {m for body in records for m in body["markets"]}}


def gate_of(records: list[dict], track: dict, candles: dict) -> dict:
    as_of = min((end_of(rows) for rows in candles.values()), default=0)
    return gate(track["ideas"], track["results"], candles, slots_of(records), as_of, records[0]["made"],
                tuple(records[-1]["looks"]))


def side_of(name: str, closes: list[float], price: float) -> str | None:
    if name == "trend":
        fast, slow = ema(closes, 20), ema(closes, 50)
        return "buy" if price > fast > slow else "sell" if price < fast < slow else None
    now = rsi(closes)
    return "buy" if now < RSI_LOW else "sell" if now > RSI_HIGH else None


def simple_idea(name: str, market: str, days: dict, price: float, made: float) -> dict | None:
    rows = [days[t] for t in sorted(days)]
    side = side_of(name, [c[3] for c in rows], price)
    if side is None:
        return None
    size, sign, digits = atr(rows), 1 if side == "buy" else -1, decimals(price)
    low, high = price - ZONE_ATR * size, price + ZONE_ATR * size
    fill = high if side == "buy" else low
    stop, target = fill - sign * RISK_ATR * size, fill + sign * REWARD_ATR * size
    return {"id": f"{name}-{market}-{int(made)}", "name": name, "market": market, "side": side, "price": price,
            "entry_low": round(low, digits), "entry_high": round(high, digits), "stop": round(stop, digits),
            "targets": [round(target, digits)], "made": made,
            "until": whole_hour(made + RULES["limits"]["max_hours"] * HOUR)}


def past_test(name: str, market: str, found: dict) -> dict:
    hours, ideas, busy_until = found["hours"], [], 0
    first = -(-min(hours) // DAY) * DAY + DAY
    for made in range(first, end_of(hours) - DAY + 1, DAY):
        days = {t: found["days"][t] for t in sorted(found["days"]) if t + DAY <= made}
        if made < busy_until or made - HOUR not in hours or len(days) < PAST_DAYS:
            continue
        idea = simple_idea(name, market, days, hours[made - HOUR][3], made)
        if idea:
            result = score(idea, hours)
            busy_until = result.get("closed_at", end_of(hours))
            ideas.append(idea)
    return {"name": name, "live": False, "from": first, "to": end_of(hours), **tracked(ideas, {market: hours})["summary"]}


def days_missed(records: list[dict]) -> int:
    first, last = (date.fromisoformat(records[i]["day"]) for i in (0, -1))
    return (last - first).days + 1 - len(records)
