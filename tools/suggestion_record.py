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
import suggestion_news as sn
from suggestion_model import CAP_USD
from suggestion_score import useless, whole_hour
from times import parsed

WORST_DAY = len(sm.SOURCES) * sa.CHART_WORST + sa.NEWS_WORST
NEWS = "news"
SIDES = {"up": "buy", "down": "sell"}
CARD_TEXTS = ("line ", "change ")
NOT_ASKED = {"direction": "nothing", "strength": "weak", "line": None, "reasons": [], "change": None, "counts": False,
             "why": "few headlines"}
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
    body = sa.chart_request(sa.chart_input(code, found, facts, now))
    data, near, move = json.loads(body["messages"][0]["content"]), [(r["seen"], r["id"]) for r in news], facts["biggest_move"]
    around, second = set(sf.seen_near(near, move["from"], move["to"])), found["second"][max(found["hours"])][3]
    kept = {"facts": facts, "input": data, "input_hash": sa.digest(data),
            "times": {name: list(sm.newest(rows, sa.SHOWN[name])) for name, rows in sm.frames(found).items()},
            "daily": [[t, round(c[3], facts["decimals"])] for t, c in sm.newest(found["days"], sm.LIMITS["whole_days"]).items()],
            "second_gap_percent": round(100 * (facts["price"] / second - 1), 4),
            "move_news": [{k: r[k] for k in ("id", "seen", "en", "fa")} for r in news if r["id"] in around],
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


def news_day(env, http, now: float) -> tuple[dict, dict | None]:
    try:
        found = sn.gather(env, lambda: http, now)
        body = sa.news_request(sa.news_input(found["headlines"], found["calendar"]))
    except Exception as e:
        return {"why": type(e).__name__, "no_data": True, "cost": 0.0}, None
    sent = json.loads(body["messages"][0]["content"])
    ids = {line[0] for line in sent["headlines"]}
    rows = [h for h in found["headlines"] if h["id"] in ids]
    kept = {"input": sent, "outlets": {h["id"]: h["outlet"] for h in rows}, "links": {h["id"]: h["url"] for h in rows},
            "times": {h["id"]: h["at"] for h in rows}, "state_media": [h["id"] for h in rows if h["state_media"]],
            **{k: found[k] for k in ("no_data", "dropped_price_titles", "sources_answered")}, "cost": 0.0}
    enough = len(rows) >= sn.AGREEMENT["min_headlines"]
    return kept, body if enough else None


def answered(answer: dict, ids: set[str], allowed: set[str], outlets: dict | None = None, code: str | None = None) -> dict:
    if answer["reply"] is None:
        return {"failed": answer["stop"]}
    try:
        found = sa.checked(answer["reply"].get(code) if code else answer["reply"], ids, allowed)
        return found if "failed" in found else sa.counted(found, outlets)
    except Exception as e:
        return {"failed": type(e).__name__}


def chart_view(kept: dict, answer: dict) -> dict:
    data = kept["input"]
    return {**answered(answer, set(data["facts"]), sa.chart_numbers(data)), "usage": answer["usage"], "reply": answer["reply"],
            "stop": answer["stop"], "answered_by": answer["model"], **({"other": answer["other"]} if "other" in answer else {})}


def news_view(code: str, news: dict, answer: dict | None) -> dict:
    if answer is None:
        return NOT_ASKED
    data = news["input"]
    ids = {line[0] for line in (*data["headlines"], *data["calendar"])}
    outlets = {ident: name for ident, name in news["outlets"].items() if ident not in news["state_media"]}
    return answered(answer, ids, sa.news_numbers(data), outlets, code)


def decide(code: str, views: tuple[dict, dict], facts: dict, made: float, is_open: bool) -> dict:
    chart, news = views
    failed = [view["failed"] for view in views if "failed" in view]
    if failed:
        return {"outcome": "failed", "why": failed[0]}
    if not (chart["counts"] and news["counts"]):
        return {"outcome": "quiet", "why": news.get("why")}
    if chart["direction"] != news["direction"]:
        return {"outcome": "disagree", "why": None}
    idea = sh.levels(code, SIDES[chart["direction"]], facts["price"], facts["atr_day"], made)
    if idea is None:
        return {"outcome": "no_room", "why": None}
    return {"outcome": "still_open", "why": None} if is_open else {"outcome": "idea", "why": None, "idea": idea}


def judged(code: str, ready: dict, news: dict, replies: dict, made: float, is_open: bool) -> dict:
    out = ready["kept"]
    views = chart_view(out, replies[code]), news_view(code, news, replies.get(NEWS))
    verdict = decide(code, views, out["facts"], made, is_open)
    if "idea" in verdict:
        verdict["idea"] = sealed_idea(verdict["idea"], sa.digest([out["input"], news["input"]]))
    return {**out, **verdict, "chart": views[0], "news": views[1], "cost": replies[code]["cost"]}


def market_day(code: str, ready: dict, news: dict, replies: dict, skipped: tuple, made: float, is_open: bool) -> dict:
    if "kept" not in ready:
        return {"outcome": "source problem", "why": ready["why"], "cost": 0.0}
    if code not in replies:
        return {**ready["kept"], "outcome": skipped[0], "why": skipped[1], "cost": 0.0}
    return judged(code, ready, news, replies, made, is_open)


def skipped_for(key, stopped: bool, no_data: bool, room: bool) -> tuple[str, str | None] | None:
    if not key or stopped:
        return "off", "checkpoint" if stopped else None
    if no_data:
        return "no_data", None
    return None if room else ("cap", None)


def asked_at_once(http, key: str, calls: dict, wait: float) -> dict:
    def one(name: str) -> dict:
        return sa.ask(http, key, calls[name], wait, sa.NEWS_WORST if name == NEWS else sa.CHART_WORST)

    return at_once(one, list(calls))


def unreadable(ready: dict, news: dict, replies: dict) -> list[str]:
    return [code for code, one in ready.items()
            if code in replies and (chart_view(one["kept"], replies[code]).get("failed") or "").startswith(CARD_TEXTS)
            and "failed" not in news_view(code, news, replies.get(NEWS))]


def with_second(kept: dict, first: dict, second: dict) -> dict:
    used, other = (first, second) if "failed" in chart_view(kept, second) else (second, first)
    return {**used, "cost": first["cost"] + second["cost"], "other": other}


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
    rows = news_rows(env)
    with ThreadPoolExecutor(1) as side:
        headlines = side.submit(news_day, env, http, now)
        ready = at_once(lambda code: prepared(http, code, rows, now), list(sm.SOURCES))
        news, news_body = headlines.result()
    known = sh.known_candles(records)
    last = records[-1]["as_of"] if records else as_of
    fresh = {code: sh.new_candles(one["hours"], known.get(code, {}), last) for code, one in ready.items()}
    candles = {code: {**found, **known.get(code, {})} for code, found in fresh.items()}
    settled, track, simple = scored(records, own, candles, as_of)
    body = {"day": today, "as_of": as_of, "engine": sa.ENGINE, "model": sa.MODEL, "prompt": sa.PROMPT_ID, "rules": sa.rules_id(),
            "candles": {code: found for code, found in fresh.items() if found}, "settled": settled,
            "gate": sh.gate_of(own, track, candles, now), "baselines": simple_ideas(ready, simple),
            "withdrawn": withdrawn(env, records), "lost": sh.lost_days(records, claimed, today), "past": [test for one in ready.values() for test in one.get("past", [])]}
    calls = {code: one["body"] for code, one in ready.items() if "body" in one}
    if calls and news_body:
        calls[NEWS] = news_body
    key = env.get("ANTHROPIC_API_KEY")
    wait = min(LONGEST_ANSWER, SECONDS - (clock() - now))
    spent = sh.spent(records, claimed, today, WORST_DAY)
    room = spent + WORST_DAY <= CAP_USD
    stopped = bool(own) and useless(track["ideas"], track["results"], own[0]["made"])
    skipped = skipped_for(key, stopped, news["no_data"], room)
    replies = asked_at_once(http, key, {} if skipped or wait < SHORTEST_ANSWER else calls, wait)
    again = unreadable(ready, news, replies)
    if again:
        wait = min(LONGEST_ANSWER, SECONDS - (clock() - now))
        cost = spent + sum(answer["cost"] for answer in replies.values()) + len(again) * sa.CHART_WORST
        if wait >= SHORTEST_ANSWER and cost <= CAP_USD:
            seconds = asked_at_once(http, key, {code: calls[code] for code in again}, wait)
            replies |= {code: with_second(ready[code]["kept"], replies[code], second) for code, second in seconds.items()}
    made, busy = clock(), sh.busy(sh.tracked(sh.ideas_of(records), candles, as_of, sh.settled_in(records)))
    markets = {code: market_day(code, one, news, replies, skipped or ("no time", None), made, code in busy) for code, one in ready.items()}
    if NEWS in replies:
        news = {**news, **{k: replies[NEWS][k] for k in ("reply", "usage", "stop", "cost")}}
    cost = sum(found["cost"] for found in markets.values()) + news["cost"]
    return {**body, "made": made, "news": news, "markets": markets, "cost": cost}


def counts(body: dict) -> str:
    outcomes = [found["outcome"] for found in body["markets"].values()]
    return (f"markets {len(outcomes)}, without prices {outcomes.count('source problem')}, no answer {outcomes.count('failed')}")


def reasons(body: dict) -> str:
    found = []
    for code, one in sorted(body["markets"].items()):
        views = {name: one.get(name, {}) for name in ("chart", NEWS)}
        broken = {name: view.get("failed") or "".join(sa.codes(view.get("dropped", [])[:1])) for name, view in views.items()}
        if one["outcome"] == "failed" or any(broken.values()):
            state = "failed" if one["outcome"] == "failed" else "dropped"
            found.append(", ".join([f"{code} {state}", *(f"{name} {why}" for name, why in broken.items() if why)]))
    return "; ".join(found)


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
        if records and (why := reasons(records[-1])):
            log(f"suggestion record: {records[-1]['day']} {why}")
        return 0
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
