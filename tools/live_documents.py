#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import time

import requests

import endpoints
import gheymat_clearing
import gheymat_messages
import gheymat_reader
import gheymat_seal
from times import parsed

HOUR = 3600
SUGGESTIONS, MARKETS, BRIEF = "v1/invest/suggestions", "v1/invest/markets", "v1/ai/brief"
MAX_HOURS = {SUGGESTIONS: 26, BRIEF: 24}
FIELDS = {
    SUGGESTIONS: {"generated_at", "setups", "watching", "results", "never_entered", "open_count", "withdrawn_count", "recent_poor",
                  "result_stats", "compared_with", "past_tests", "earlier_records", "record", "how_it_works", "markets"},
    MARKETS: {"generated_at", "markets", "currency_strength", "events", "credits"},
    BRIEF: {"generatedAt", "en", "fa", "cards"},
}
ROW_FIELDS = {
    SUGGESTIONS: {"id", "name_key", "kind", "price", "price_at", "decimals", "change_percent", "frames"},
    MARKETS: {"id", "group", "kind", "price", "price_at", "decimals", "credit"},
}
SOURCES = {gheymat_clearing.LOGICAL: gheymat_clearing, gheymat_messages.LOGICAL: gheymat_messages}


def fetched(http, reader, logical: str) -> tuple[dict, int]:
    answer = http.get(f"{endpoints.FEED}/v1/{reader.opaque_path(logical)}", timeout=10)
    if answer.status_code != 200:
        raise ValueError(f"status {answer.status_code}")
    envelope = answer.json()
    return gheymat_seal.open_envelope(envelope, reader.payload_key, reader.public_key, logical, None), envelope["issued"]


def hours(now: float, moment: float) -> float:
    return round((now - moment) / HOUR, 1)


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
        rows = doc.get("markets", [])
        facts += [f"{row.get('id')} {hours(now, parsed(row['price_at']).timestamp())} h" for row in rows if "price_at" in row]
        problems += [f"{row.get('id')} without {name}" for row in rows for name in sorted(ROW_FIELDS[logical] - row.keys())]
        problems += [] if rows else ["no markets"]
    if logical == SUGGESTIONS:
        facts.append(f"analysts: {doc['analysts'].get('mode')}" if doc.get("analysts") else "analysts: absent")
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
    for logical in (SUGGESTIONS, MARKETS, BRIEF, *SOURCES):
        try:
            doc, issued = fetched(http, reader, logical)
            facts, problems = notes(logical, doc, now)
            facts.insert(0, f"sealed {hours(now, issued)} h ago")
        except Exception as error:
            facts, problems = [], [str(error) if isinstance(error, ValueError) and str(error).startswith("status ") else type(error).__name__]
        failed = failed or bool(problems)
        log(f"{logical}: {'PROBLEM: ' + ', '.join(problems) if problems else 'ok'} ({'; '.join(facts)})")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
