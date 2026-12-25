#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

import day_record as dr
import headline_log
import suggestion_ask as sa
import suggestion_facts as sf
import suggestion_history as sh
import suggestion_market as sm
from suggestion_score import whole_hour
from times import parsed

CAP_USD = 20.0
WORST_DAY = len(sm.SOURCES) * sa.WORST_USD
SETTLE = 5
SECONDS, LONGEST_ANSWER, SHORTEST_ANSWER = 170, 150, 60
CLAIM = Path(".suggestion-claim") / sh.CLAIM_FILE
PROOF = ("market", "side", "price", "entry_low", "entry_high", "stop", "targets", "made", "until", "model", "prompt", "rules",
         "input_hash", "salt")


def news_rows(env) -> list[dict]:
    try:
        rows = headline_log.read_rows(dr.STATE, headline_log.state_keys(env))
        news = [{"id": r["id"], "seen": parsed(r["first_seen"]).timestamp(), "category": r.get("category"),
                 "text": r.get("summary_en") or r.get("title") or "", "en": r.get("summary_en"), "fa": r.get("summary_fa")}
                for r in rows]
    except (headline_log.LogError, OSError, KeyError, ValueError, AttributeError, TypeError):
        return []
    return sorted(news, key=lambda r: r["seen"])


def looked_at(code: str, found: dict, news: list[dict], now: float) -> dict:
    facts = sf.build(found)
    body = sa.request_body(sa.input_for(code, found, facts, news, now))
    data, near, move = json.loads(body["messages"][0]["content"]), [(r["seen"], r["id"]) for r in news], facts["biggest_move"]
    around, second = set(sf.seen_near(near, move["from"], move["to"])), found["second"][max(found["hours"])][3]
    kept = {"facts": facts, "input": data, "input_hash": sa.digest(data),
            "times": {name: list(sm.newest(rows, sa.SHOWN[name])) for name, rows in sm.frames(found).items()},
            "daily": [[t, round(c[3], facts["decimals"])] for t, c in sm.newest(found["days"], sm.LIMITS["whole_days"]).items()],
            "second_gap_percent": round(100 * (facts["price"] / second - 1), 4),
            "news": [{k: r[k] for k in ("id", "seen", "en", "fa")} for r in news if r["id"] in around],
            "checks": sf.checks(found, near)}
    return {"body": body, "kept": kept,
            "simple": {name: sh.simple_idea(name, code, found["days"], facts["price"], now) for name in sh.BASELINES},
            "past": [{"market": code, **sh.past_test(name, code, found)} for name in sh.BASELINES]}


def prepared(session, code: str, news: list[dict], now: float) -> dict:
    hours: dict = {}
    try:
        found = sm.SOURCES[code](session, code, now)
        why = sm.problem(found, now)
        hours = found["hours"] if why in sm.COMPARED else {}
        return {"hours": hours, "why": why} if why else {"hours": hours, **looked_at(code, found, news, now)}
    except Exception as e:
        return {"hours": hours, "why": type(e).__name__}


def at_once(work, codes) -> dict:
    if not codes:
        return {}
    with ThreadPoolExecutor(len(codes)) as pool:
        return dict(zip(codes, pool.map(work, codes)))


def sealed_idea(idea: dict, input_hash: str) -> dict:
    full = {**idea, "model": sa.MODEL, "prompt": sa.PROMPT_ID, "rules": sa.rules_id(), "input_hash": input_hash,
            "salt": secrets.token_hex(16)}
    proof = sa.digest({name: full[name] for name in PROOF})
    return {**full, "id": proof[:16], "hash": proof}


def judged(code: str, ready: dict, answer: dict | None, skipped: str, made: float) -> dict:
    if "kept" not in ready:
        return {"outcome": "source problem", "why": ready["why"], "cost": 0.0}
    out = ready["kept"]
    if answer is None:
        return {**out, "outcome": skipped, "cost": 0.0}
    try:
        verdict = sa.checked(code, answer, out["input"], out["facts"], made)
        if "idea" in verdict:
            verdict["idea"] = sealed_idea(verdict["idea"], out["input_hash"])
    except Exception as e:
        verdict = {"outcome": "dropped", "why": type(e).__name__}
    return {**out, **verdict, "cost": answer["cost"], "usage": answer["usage"], "reply": answer["reply"], "stop": answer["stop"],
            "answered_by": answer["model"]}


def simple_ideas(ready: dict[str, dict], tracks: dict[str, dict]) -> list[dict]:
    return [one["simple"][name] for name, track in tracks.items() for code, one in ready.items()
            if one.get("simple", {}).get(name) and code not in sh.busy(track)]


def withdrawn(env, records: list[dict]) -> list[str]:
    named = set((env.get("SUGGESTIONS_WITHDRAWN") or "").replace(",", " ").split())
    before = {ident for body in records for ident in body["withdrawn"]}
    return sorted(named & {idea["id"] for idea in sh.ideas_of(records)} - before)


def scored(records: list[dict], own: list[dict], candles: dict, as_of: int) -> tuple[dict, dict, dict]:
    known = sh.settled_in(records)

    def track(ideas: list[dict]) -> dict:
        return sh.tracked(ideas, candles, as_of, known)

    every = [sh.ideas_of(records), *(sh.simple_ideas_of(records, name) for name in sh.BASELINES)]
    settled = {ident: result for ideas in every for ident, result in sh.newly_settled(track(ideas), known).items()}
    return settled, track(sh.ideas_of(own)), {name: track(sh.simple_ideas_of(own, name)) for name in sh.BASELINES}


def build(env, http, records: list[dict], claimed: list[str], clock, now: float) -> dict:
    today, as_of, own = sh.day_of(now), whole_hour(now), sh.current(records, sa.ENGINE)
    news = news_rows(env)
    ready = at_once(lambda code: prepared(http, code, news, now), list(sm.SOURCES))
    known = sh.known_candles(records)
    last = records[-1]["as_of"] if records else as_of
    fresh = {code: sh.new_candles(one["hours"], known.get(code, {}), last) for code, one in ready.items()}
    candles = {code: {**rows, **known.get(code, {})} for code, rows in fresh.items()}
    settled, track, simple = scored(records, own, candles, as_of)
    body = {"day": today, "as_of": as_of, "engine": sa.ENGINE, "model": sa.MODEL, "prompt": sa.PROMPT_ID, "rules": sa.rules_id(),
            "candles": {code: rows for code, rows in fresh.items() if rows}, "settled": settled,
            "gate": sh.gate_of(own, track, candles, now), "baselines": simple_ideas(ready, simple),
            "withdrawn": withdrawn(env, records), "lost": sh.lost_days(records, claimed, today), "past": [test for one in ready.values() for test in one.get("past", [])]}
    busy = sh.busy(track)
    wanted = {code: one["body"] for code, one in ready.items() if "body" in one and code not in busy}
    wait = min(LONGEST_ANSWER, SECONDS - (clock() - now))
    room = sh.spent(records, claimed, today, WORST_DAY) + len(wanted) * sa.WORST_USD <= CAP_USD
    skipped = "cap" if not room else "no time"
    replies = at_once(lambda code: sa.ask(http, env["ANTHROPIC_API_KEY"], wanted[code], wait),
                      list(wanted) if room and wait >= SHORTEST_ANSWER else [])
    made = clock()
    markets = {code: judged(code, one, replies.get(code), "open" if code in busy else skipped, made) for code, one in ready.items()}
    return {**body, "made": made, "markets": markets, "cost": sum(found["cost"] for found in markets.values())}


def counts(body: dict) -> str:
    outcomes = [found["outcome"] for found in body["markets"].values()]
    return (f"markets {len(outcomes)}, without prices {outcomes.count('source problem')}, no answer {outcomes.count('no answer')}")


def claimed_with(hub: dr.GitHub, ident: str) -> list[dict]:
    for attempt in range(dr.TRIES):
        found = sh.claims(hub)
        if ident in [claim["id"] for claim in found]:
            return found
        if attempt < dr.TRIES - 1:
            dr.pause(SETTLE)
    raise dr.NotReady("the day is not claimed")


def checked_day(env, keys, files: dict[str, bytes], is_open: bool) -> None:
    CLAIM.parent.mkdir(parents=True, exist_ok=True)
    CLAIM.write_bytes(dr.sealed(sh.newest_of(files), keys))
    if env.get("GITHUB_OUTPUT"):
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(f"open={str(is_open).lower()}\n")


def record(env, log, clock, hub: dr.GitHub, http, check: bool) -> int:
    keys = headline_log.state_keys({headline_log.STATE_ENV: env.get(headline_log.STATE_ENV)}, sh.INFO)
    if not keys:
        raise dr.NotReady("no state key")
    now = clock()
    files, records = sh.loaded(hub, keys)
    claimed = sh.claims(hub) if check else claimed_with(hub, env.get("CLAIM_ID", ""))
    sh.nothing_lost(hub, keys, claimed, files)
    today = sh.day_of(now)
    is_open = today not in files
    if check or not is_open:
        checked_day(env, keys, files, is_open)
        log(f"suggestion record: {today} open {is_open}, earlier files {len(files)}")
        return 0
    if not env.get("ANTHROPIC_API_KEY"):
        raise dr.NotReady("no model key")
    body = build(env, http, records, [claim["day"] for claim in claimed], clock, now)
    before = hashlib.sha256(files[max(files)]).hexdigest() if files else None
    dr.keep({**files, today: dr.sealed({**body, "previous": before}, keys)}, sh.OUT)
    raw = (sh.OUT / f"{today}.bin").read_bytes()
    log(f"suggestion record: {today} read back, {counts(dr.opened(raw, keys, sh.REQUIRED))}, earlier files {len(files)}")
    log(f"suggestion record: sealed sha256 {hashlib.sha256(raw).hexdigest()}")
    return 0


def main(argv=None, env=None, log=print) -> int:
    env = os.environ if env is None else env
    argv = sys.argv[1:] if argv is None else argv
    try:
        return record(env, log, lambda: math.ceil(time.time()), dr.GitHub(env), requests, "--check" in argv)
    except dr.NotReady as e:
        log(f"::error::suggestion record: not sealed, {e}")
    except Exception as e:
        log(f"::error::suggestion record: failed ({type(e).__name__})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
