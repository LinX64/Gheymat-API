from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, date, datetime
from operator import itemgetter
from pathlib import Path

import requests

import day_record as dr
from suggestion_facts import atr, ema, rsi
from suggestion_market import decimals
from suggestion_score import DAY, HOUR, OPEN_STATES, RULES, SCORE, costs_of, end_of, fill_price, gate, score, summary, whole_hour

INFO = b"suggestion-record"
ARTIFACT, CLAIM = "suggestion-record", "suggestion-claim"
REQUIRED = frozenset({"day", "made", "as_of", "engine", "previous", "markets", "candles", "baselines", "settled", "gate", "withdrawn", "cost", "lost"})
KEEP_COPIES, PAGES = 3, 10
BRANCH = "master"
CLAIM_FILE = "claim.bin"
CLAIM_FIELDS = frozenset({"day", "sha256"})
OUT = Path(".suggestion-out")
FIRST_HOURS = 48
ASKED = ("idea", "still_open", "disagree", "quiet", "no_room", "failed")
BASELINES = ("trend", "bounce")
RSI_LOW, RSI_HIGH = 35, 65
PAST_DAYS = 200


def stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat()


def day_of(moment: float) -> str:
    return stamp(moment)[:10]


def own_items(hub: dr.GitHub, name: str) -> list[dict]:
    items: list[dict] = []
    for page in range(1, PAGES + 1):
        found = hub.get("/actions/artifacts", name=name, per_page=100, page=page).json()["artifacts"]
        items += found
        if len(found) < 100:
            break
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
        for item in reversed(fresh):
            for name, raw in dr.downloaded(hub, item["archive_download_url"]).items():
                if match := dr.MEMBER.fullmatch(name):
                    files.setdefault(match[1], raw)
        records = [dr.opened(files[day], keys, REQUIRED) for day in sorted(files)]
    except Exception as e:
        raise dr.NotReady(f"stored days cannot be read ({type(e).__name__})") from e
    if [r["day"] for r in records] != sorted(files) or not unbroken(files, records):
        raise dr.NotReady("stored days do not follow each other")
    return files, records


def claims(hub: dr.GitHub) -> list[dict]:
    try:
        return [{"id": str(i["id"]), "day": i["created_at"][:10], "expired": i["expired"], "url": i["archive_download_url"]}
                for i in own_items(hub, CLAIM)]
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        raise dr.NotReady(f"claims cannot be read ({type(e).__name__})") from e


def newest_of(files: dict[str, bytes]) -> dict:
    day = max(files, default=None)
    return {"day": day, "sha256": hashlib.sha256(files[day]).hexdigest() if day else None}


def nothing_lost(hub: dr.GitHub, keys, claimed: list[dict], files: dict[str, bytes]) -> None:
    last = next((c for c in reversed(claimed) if not c["expired"]), None)
    if last is None:
        return
    try:
        seen = dr.opened(dr.downloaded(hub, last["url"])[CLAIM_FILE], keys, CLAIM_FIELDS)
        day, wanted = seen["day"], seen["sha256"]
    except Exception as e:
        raise dr.NotReady(f"the last claim cannot be read ({type(e).__name__})") from e
    if day and (day not in files or hashlib.sha256(files[day]).hexdigest() != wanted):
        raise dr.NotReady("a stored day is gone")


def spent(records: list[dict], claimed: list[str], today: str, worst_day: float) -> float:
    costs = {r["day"]: r["cost"] for r in records if r["day"][:7] == today[:7]}
    lost = sum(claimed.count(day) - (day in costs or day == today) for day in set(claimed) if day[:7] == today[:7])
    return sum(costs.values()) + lost * worst_day


def lost_days(records: list[dict], claimed: list[str], today: str) -> list[str]:
    return sorted({day for day in claimed if day < today} - {body["day"] for body in records})


def known_candles(records: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for body in records:
        for market, rows in body["candles"].items():
            kept = out.setdefault(market, {})
            for t, row in rows.items():
                kept.setdefault(int(t), tuple(row))
    return out


def new_candles(hours: dict, known: dict, last_as_of: int) -> dict:
    if not known:
        return {t: c for t, c in hours.items() if t >= end_of(hours) - FIRST_HOURS * HOUR}
    settled = last_as_of - SCORE["gap_hours"] * HOUR
    return {t: c for t, c in hours.items() if t not in known and t > min(known) and t + HOUR > settled}


def asked(body: dict) -> bool:
    return any(found["outcome"] in ASKED for found in body["markets"].values())


def current(records: list[dict], engine: str) -> list[dict]:
    first = next((i for i in range(len(records), 0, -1) if records[i - 1]["engine"] != engine), 0)
    start = next((i for i in range(first, len(records)) if asked(records[i])), len(records))
    return records[start:]


def settled_in(records: list[dict]) -> dict[str, dict]:
    return {ident: result for body in reversed(records) for ident, result in body["settled"].items()}


def ideas_of(records: list[dict]) -> list[dict]:
    return [{**found["idea"], "day": body["day"]}
            for body in records for found in body["markets"].values() if found["outcome"] == "idea"]


def tracked(ideas: list[dict], candles: dict, as_of: int, known: dict) -> dict:
    results = [known.get(idea["id"]) or score(idea, candles.get(idea["market"], {}), as_of) for idea in ideas]
    return {"ideas": ideas, "results": results, "summary": summary(ideas, results)}


def busy(track: dict) -> set[str]:
    return {i["market"] for i, r in zip(track["ideas"], track["results"]) if r["state"] in OPEN_STATES}


def newly_settled(track: dict, known: dict) -> dict[str, dict]:
    return {i["id"]: r for i, r in zip(track["ideas"], track["results"]) if r["state"] not in OPEN_STATES and i["id"] not in known}


def simple_ideas_of(records: list[dict], name: str) -> list[dict]:
    return [i for body in records for i in body["baselines"] if i["name"] == name]


def slots_of(records: list[dict]) -> dict[str, list[float]]:
    return {market: [body["made"] for body in records if body["markets"].get(market, {}).get("outcome") in ASKED]
            for market in {m for body in records for m in body["markets"]}}


def gate_of(records: list[dict], track: dict, candles: dict, now: float) -> dict:
    first, looks = (records[0]["made"], records[-1]["gate"]["looks"]) if records else (now, [])
    known = defaultdict(dict, candles)
    return gate(track["ideas"], track["results"], known, slots_of(records), now, first, tuple(looks))


def side_of(name: str, closes: list[float], price: float) -> str | None:
    if name == "trend":
        fast, slow = ema(closes, 20), ema(closes, 50)
        return "buy" if price > fast > slow else "sell" if price < fast < slow else None
    now = rsi(closes)
    return "buy" if now < RSI_LOW else "sell" if now > RSI_HIGH else None


def levels(market: str, side: str, price: float, size: float, made: float) -> dict | None:
    rule, sign, digits = RULES["levels"], 1 if side == "buy" else -1, decimals(price)
    idea = {"market": market, "side": side, "price": price, "entry_low": round(price - rule["zone_atr"] * size, digits),
            "entry_high": round(price + rule["zone_atr"] * size, digits), "made": made,
            "until": whole_hour(made + rule["hours"] * HOUR)}
    fill, rate = fill_price(idea), costs_of(market)["side"]
    stop, target = round(fill - sign * rule["stop_atr"] * size, digits), round(fill + sign * rule["target_atr"] * size, digits)
    reward = abs(target - fill) - rate * (fill + target)
    if reward < rule["min_reward_to_risk"] * (abs(fill - stop) + rate * (fill + stop)):
        return None
    return {**idea, "stop": stop, "targets": [target]}


def simple_idea(name: str, market: str, days: dict, price: float, made: float) -> dict | None:
    rows = [days[t] for t in sorted(days)]
    side = side_of(name, [c[3] for c in rows], price)
    if side is None:
        return None
    found = levels(market, side, price, atr(rows), made)
    return found and {"id": f"{name}-{market}-{int(made)}", "name": name, **found}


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
    return {"name": name, "live": False, "from": first, "to": end_of(hours), **tracked(ideas, {market: hours}, end_of(hours), {})["summary"]}


def days_missed(records: list[dict]) -> int:
    first, last = (date.fromisoformat(records[i]["day"]) for i in (0, -1))
    return (last - first).days + 1 - len(records)
