#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

import day_record as dr
import headline_log
import suggestion_ask as sa
import suggestion_facts as sf
import suggestion_history as sh
import suggestion_market as sm
from times import parsed

CAP_USD = 20.0
WORST_DAY = len(sm.SOURCES) * sa.WORST_USD
SETTLE = 5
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


def prepared(session, code: str, news: list[dict], now: float) -> dict:
    found = {"hours": {}, "days": {}, "second": {}}
    try:
        found = sm.SOURCES[code](session, code, now)
        why = sm.problem(found, now)
        if why:
            return {"found": found, "why": why}
        facts = sf.build(found)
        body = sa.request_body(sa.input_for(code, found, facts, news, now))
    except Exception as e:
        return {"found": found, "why": type(e).__name__}
    return {"found": found, "facts": facts, "body": body, "input": json.loads(body["messages"][0]["content"])}


def answers(http, key: str, wanted: dict[str, dict]) -> dict[str, dict]:
    if not wanted:
        return {}
    with ThreadPoolExecutor(len(wanted)) as pool:
        waiting = {code: pool.submit(sa.ask, http, key, body) for code, body in wanted.items()}
        return {code: future.result() for code, future in waiting.items()}


def sealed_idea(idea: dict, input_hash: str) -> dict:
    full = {**idea, "model": sa.MODEL, "prompt": sa.PROMPT_ID, "rules": sa.rules_id(), "input_hash": input_hash,
            "salt": secrets.token_hex(16)}
    proof = sa.digest({name: full[name] for name in PROOF})
    return {**full, "id": proof[:16], "hash": proof}


def kept_facts(ready: dict, news: list[dict]) -> dict:
    found, facts = ready["found"], ready["facts"]
    near, move = [(r["seen"], r["id"]) for r in news], facts["biggest_move"]
    around = set(sf.seen_near(near, move["from"], move["to"]))
    second = found["second"][max(found["hours"])][3]
    return {"facts": facts, "input": ready["input"], "input_hash": sa.digest(ready["input"]),
            "times": {name: list(sm.newest(rows, sa.SHOWN[name])) for name, rows in sm.frames(found).items()},
            "second_gap_percent": round(100 * (facts["price"] / second - 1), 4),
            "news": [{k: r[k] for k in ("id", "seen", "en", "fa")} for r in news if r["id"] in around],
            "checks": sf.checks(found, near)}


def judged(code: str, ready: dict, answer: dict | None, skipped: str, news: list[dict], made: float) -> dict:
    if "facts" not in ready:
        return {"outcome": "source problem", "why": ready["why"], "cost": 0.0}
    out = {**kept_facts(ready, news), "cost": 0.0}
    if answer is None:
        return {**out, "outcome": skipped}
    try:
        verdict = sa.checked(code, answer, ready["input"], ready["facts"], made)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as e:
        verdict = {"outcome": "dropped", "why": type(e).__name__}
    if "idea" in verdict:
        verdict["idea"] = sealed_idea(verdict["idea"], out["input_hash"])
    return {**out, **verdict, "cost": answer["cost"], "usage": answer["usage"], "reply": answer["reply"], "stop": answer["stop"],
            "answered_by": answer["model"]}


def simple_ideas(ready: dict[str, dict], records: list[dict], candles: dict, made: float) -> list[dict]:
    out = []
    for name in sh.BASELINES:
        busy = sh.busy(sh.baseline_track(records, name, candles))
        for code, one in ready.items():
            if "facts" in one and code not in busy:
                out.append(sh.simple_idea(name, code, one["found"]["days"], one["facts"]["price"], made))
    return [idea for idea in out if idea]


def withdrawn(env, records: list[dict]) -> list[str]:
    named = set((env.get("SUGGESTIONS_WITHDRAWN") or "").replace(",", " ").split())
    before = {ident for body in records for ident in body["withdrawn"]}
    return sorted(named & {idea["id"] for idea in sh.ideas_of(records)} - before)


def build(env, http, records: list[dict], claimed: list[str], clock) -> dict:
    now = clock()
    today, own = sh.day_of(now), [r for r in records if r["engine"] == sa.ENGINE]
    news = news_rows(env)
    ready = {code: prepared(http, code, news, now) for code in sm.SOURCES}
    known = sh.known_candles(records)
    fresh = {code: sh.new_candles(one["found"]["hours"], known.get(code, {})) for code, one in ready.items()}
    candles = {code: {**rows, **known.get(code, {})} for code, rows in fresh.items()}
    busy = sh.busy(sh.tracked(sh.ideas_of(own), candles))
    wanted = {code: one["body"] for code, one in ready.items() if "body" in one and code not in busy}
    room = sh.spent(records, claimed, today, WORST_DAY) + len(wanted) * sa.WORST_USD <= CAP_USD
    replies = answers(http, env["ANTHROPIC_API_KEY"], wanted) if room else {}
    made = clock()
    markets = {code: judged(code, one, replies.get(code), "open" if code in busy else "cap", news, made)
               for code, one in ready.items()}
    body = {"day": today, "made": made, "engine": sa.ENGINE, "model": sa.MODEL, "prompt": sa.PROMPT_ID, "rules": sa.rules_id(),
            "markets": markets, "candles": {code: rows for code, rows in fresh.items() if rows},
            "baselines": simple_ideas(ready, own, candles, made), "withdrawn": withdrawn(env, records),
            "past": [{"market": code, **sh.past_test(name, code, one["found"])} for code, one in ready.items() if "facts" in one
                     for name in sh.BASELINES],
            "cost": sum(found["cost"] for found in markets.values()), "looks": own[-1]["looks"] if own else []}
    every = [*own, body]
    return {**body, "looks": sh.gate_of(every, sh.tracked(sh.ideas_of(every), candles), candles)["looks"]}


def counts(body: dict) -> str:
    outcomes = [found["outcome"] for found in body["markets"].values()]
    return (f"markets {len(outcomes)}, asked {sum(o in sh.ASKED for o in outcomes)}, "
            f"without prices {outcomes.count('source problem')}, no answer {outcomes.count('no answer')}")


def claimed_days(hub: dr.GitHub, today: str) -> list[str]:
    for attempt in range(dr.TRIES):
        found = sh.claims(hub)
        if today in found:
            return found
        if attempt < dr.TRIES - 1:
            dr.pause(SETTLE)
    raise dr.NotReady("the day is not claimed")


def record(env, log, clock, hub: dr.GitHub, http, check: bool) -> int:
    keys = headline_log.state_keys({headline_log.STATE_ENV: env.get(headline_log.STATE_ENV)}, sh.INFO)
    if not keys:
        raise dr.NotReady("no state key")
    files, records = sh.loaded(hub, keys)
    today = sh.day_of(clock())
    is_open = today not in files
    if check or not is_open:
        if env.get("GITHUB_OUTPUT"):
            with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
                handle.write(f"open={str(is_open).lower()}\n")
        log(f"suggestion record: {today} open {is_open}, earlier files {len(files)}")
        return 0
    if not env.get("ANTHROPIC_API_KEY"):
        raise dr.NotReady("no model key")
    body = build(env, http, records, claimed_days(hub, today), clock)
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
        return record(env, log, time.time, dr.GitHub(env), requests, "--check" in argv)
    except dr.NotReady as e:
        log(f"::error::suggestion record: not sealed, {e}")
    except Exception as e:
        log(f"::error::suggestion record: failed ({type(e).__name__})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
