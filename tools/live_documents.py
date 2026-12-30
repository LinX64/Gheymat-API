#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from datetime import timedelta

import requests

import endpoints
import gheymat_clearing
import gheymat_markets
import gheymat_messages
import gheymat_reader
import gheymat_seal
import invest_markets
import suggestion_market
from times import parsed

HOUR = 3600
SUGGESTIONS, MARKETS, BRIEF = "v1/invest/suggestions", "v1/invest/markets", "v1/ai/brief"
FACTS = "v1/invest/facts"
MAX_HOURS = {SUGGESTIONS: 26, FACTS: 26, BRIEF: 24}
SEAL_DAYS = {BRIEF: 1, gheymat_clearing.LOGICAL: 1}
PRICE_AGE = {"metals": invest_markets.METAL_MAX_AGE, "energy": invest_markets.ENERGY_MAX_AGE, "forex": invest_markets.FOREX_MAX_AGE,
             "crypto": timedelta(hours=28)}
GROUPS = {SUGGESTIONS: {"crypto"}, MARKETS: {"metals", "energy", "forex"}}
FIELDS = {
    SUGGESTIONS: {"generated_at", "setups", "watching", "results", "never_entered", "open_count", "withdrawn_count", "recent_poor",
                  "result_stats", "compared_with", "past_tests", "earlier_records", "record", "how_it_works", "markets"},
    MARKETS: {"generated_at", "markets", "currency_strength", "events", "credits"},
    BRIEF: {"generatedAt", "en", "fa", "cards"},
    FACTS: {"generated_at", "markets"},
}
ROW_FIELDS = {
    SUGGESTIONS: {"id", "name_key", "kind", "price", "price_at", "decimals", "change_percent", "frames"},
    MARKETS: {"id", "group", "kind", "price", "price_at", "decimals", "credit"},
}
SOURCES = {gheymat_clearing.LOGICAL: gheymat_clearing, gheymat_messages.LOGICAL: gheymat_messages}


def fetched(http, reader, logical: str, now: float) -> tuple[dict, int]:
    answer = http.get(f"{endpoints.FEED}/v1/{reader.opaque_path(logical)}", timeout=10)
    if answer.status_code != 200:
        raise ValueError(f"status {answer.status_code}")
    envelope = answer.json()
    limit = SEAL_DAYS.get(logical, 7) * 24 * HOUR
    return gheymat_seal.open_envelope(envelope, reader.payload_key, reader.public_key, logical, limit, now=now), envelope["issued"]


def hours(now: float, moment: float) -> float:
    return round((now - moment) / HOUR, 1)


def group_of(row: dict) -> str | None:
    return row.get("group", row.get("kind"))


def series_note(row: dict) -> str:
    days = (row.get("daily") or {}).get("t") or []
    since = f" since {str(days[0])[:10]}" if days else ""
    hourly = next((len(frame.get("t") or []) for frame in row.get("frames") or [] if frame.get("frame") == "1h"), 0)
    return f", {len(days)} days{since}{f', {hourly} hours' if hourly else ''}{'' if 'change_percent' in row else ', no change'}"


def raw_note(row: dict, now: float) -> str:
    if not isinstance(row.get("asOf"), str):
        return f"{row.get('code')} unreadable"
    return f"{row.get('code')} {hours(now, parsed(row['asOf']).timestamp())} h{'' if row.get('previous') else ', no previous'}"


def row_notes(logical: str, rows: list[dict], now: float) -> tuple[list[str], list[str]]:
    facts, problems = [], [f"no {name}" for name in sorted(GROUPS[logical] - {group_of(row) for row in rows})]
    if logical == MARKETS:
        facts += [f"absent {name}" for name in sorted(invest_markets.DECIMALS.keys() - {row.get("id") for row in rows})]
    for row in rows:
        problems += [f"{row.get('id')} without {name}" for name in sorted(ROW_FIELDS[logical] - row.keys())]
        if "price_at" in row:
            age = hours(now, parsed(row["price_at"]).timestamp())
            facts.append(f"{row.get('id')} {age} h{series_note(row) if logical == MARKETS else ''}")
            if timedelta(hours=age) > PRICE_AGE.get(group_of(row), timedelta.max):
                problems.append(f"{row.get('id')} price too old")
    return facts, problems


def answer_notes(verdicts: list[dict]) -> tuple[str, list[str]]:
    states = Counter(row["state"] for row in verdicts)
    told = {name: sum(bool((row.get(name) or {}).get("line")) for row in verdicts) for name in ("chart", "news")}
    fact = (f"answers {len(verdicts)}: {', '.join(f'{state} {count}' for state, count in sorted(states.items()))}; "
            f"with a text: chart {told['chart']}, news {told['news']}")
    return fact, [f"{states['failed']} coins without an answer"] if states["failed"] else [] if verdicts else ["no answers"]


def notes(logical: str, doc: dict, now: float) -> tuple[list[str], list[str]]:
    facts, problems = [], []
    stamp = doc.get("generated_at") or doc.get("generatedAt")
    if stamp:
        age = hours(now, parsed(stamp).timestamp())
        facts.append(f"made {age} h ago")
        if age > MAX_HOURS.get(logical, float("inf")):
            problems.append("too old")
    problems += [f"no {name}" for name in sorted(FIELDS.get(logical, set()) - doc.keys())]
    if logical in ROW_FIELDS:
        ages, gaps = row_notes(logical, doc.get("markets", []), now)
        facts += ages
        problems += gaps
    if logical == FACTS:
        ages = {row["market_id"]: hours(now, parsed(row["price_at"]).timestamp()) for row in doc.get("markets", [])}
        facts += [f"{name} {age} h" for name, age in ages.items()]
        problems += [f"no {name}" for name in sorted(suggestion_market.NAMES.keys() - ages.keys())]
    if logical == gheymat_markets.MARKETS:
        rows = [row for group in doc.get("groups", []) for row in group.get("rows", [])]
        facts += [raw_note(row, now) for row in rows]
        facts += [f"absent {code}" for code in (*gheymat_markets.ENERGY, *gheymat_markets.METALS)
                  if code not in {row["code"] for row in rows}]
    if logical == SUGGESTIONS:
        facts.append(f"analysts: {doc['analysts'].get('mode')}" if doc.get("analysts") else "analysts: absent")
        if (doc.get("analysts") or {}).get("mode") == "unproven":
            fact, gaps = answer_notes(doc["analysts"]["verdicts"])
            facts.append(fact)
            problems += gaps
    if logical in SOURCES:
        source = SOURCES[logical]
        same = doc == source.build(json.loads(source.SOURCE.read_text(encoding="utf-8")))
        problems += [] if same else ["not the same as its source file"]
    return facts, problems


def main(http=requests, now: float | None = None, log=print) -> int:
    reader, now = gheymat_reader.Reader.from_env(), now or time.time()
    if reader is None:
        log("live documents: no key")
        return 1
    failed = False
    for logical in (SUGGESTIONS, MARKETS, BRIEF, *SOURCES, FACTS, gheymat_markets.MARKETS):
        try:
            doc, issued = fetched(http, reader, logical, now)
            facts, problems = notes(logical, doc, now)
            facts.insert(0, f"sealed {hours(now, issued)} h ago")
        except Exception as error:
            facts, problems = [], [str(error) if isinstance(error, ValueError) and str(error).startswith("status ") else type(error).__name__]
        failed = failed or bool(problems) and logical != gheymat_markets.MARKETS
        log(f"{logical}: {'PROBLEM: ' + ', '.join(problems) if problems else 'ok'} ({'; '.join(facts)})")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
