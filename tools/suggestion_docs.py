#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import time
from bisect import bisect_right
from itertools import groupby
from operator import itemgetter
from pathlib import Path

import day_record as dr
import headline_log
import suggestion_history as sh
from archive_store import write_atomic
from suggestion_ask import ENGINE
from suggestion_facts import position_size
from suggestion_market import NAMES
from suggestion_score import (DAY, GATE, HOUR, OPEN_STATES, RULES, SCORE, costs_of, holding, in_order, intervals, iso_day,
                              needed, random_result, start_of_day, summary)

IDEAS, FACTS = "v1/invest/suggestions", "v1/invest/facts"
SWITCHES = {IDEAS: "SUGGESTIONS_SHOW", FACTS: "SUGGESTION_FACTS_SHOW"}
STORED, FIELDS = "invest.bin", frozenset({"day", "wanted", "documents"})
STEPS = {"1h": HOUR, "4h": 4 * HOUR, "1d": DAY}
MARKED = "1d"
KIND = "crypto"
FRESH_HOURS = 26
EXAMPLE = {"account": 1000.0, "risk_percent": SCORE["risk_percent"], "stop_atr": 1.5}
QUIET = {"en": "No suggestion now", "fa": "فعلاً پیشنهادی نیست"}
HOW = [
    {"en": "Code reads closed candles and works out the levels. An AI model then proposes one idea or none.",
     "fa": "برنامه شمع‌های بسته‌شده را می‌خواند و سطح‌ها را حساب می‌کند. بعد یک مدل هوش مصنوعی یک ایده می‌دهد یا هیچ."},
    {"en": "Code checks every level and every number. An answer that breaks a rule is dropped.",
     "fa": "برنامه همه سطح‌ها و عددها را بررسی می‌کند. پاسخی که قانونی را بشکند کنار گذاشته می‌شود."},
    {"en": "Each idea is stored with a fixed hash before its result is known. Nothing is changed later.",
     "fa": "هر ایده پیش از روشن شدن نتیجه با یک اثر انگشت ثابت ذخیره می‌شود و بعد تغییر نمی‌کند."},
    {"en": "Costs are taken off. If stop and target fall in one candle, it counts as a loss.",
     "fa": "هزینه‌ها کم می‌شود. اگر حد ضرر و هدف در یک شمع باشند، زیان حساب می‌شود."},
    {"en": "Losses, ideas never entered and withdrawn ideas stay in the record. This is information, not advice.",
     "fa": "زیان‌ها، ایده‌های واردنشده و پس‌گرفته‌شده در کارنامه می‌مانند. این اطلاعات است، نه توصیه."},
]
HOW_FREE = [
    {"en": "Code reads closed candles and works out the levels. It makes no suggestions at the moment.",
     "fa": "برنامه شمع‌های بسته‌شده را می‌خواند و سطح‌ها را حساب می‌کند. فعلاً پیشنهادی نمی‌دهد."},
    {"en": "This is information, not advice.", "fa": "این اطلاعات است، نه توصیه."},
]


def is_fresh(body: dict, now: float) -> bool:
    return now - body["made"] <= FRESH_HOURS * HOUR


def newest(records: list[dict], market: str) -> dict | None:
    return next((r["markets"][market] for r in reversed(records) if "facts" in r["markets"].get(market, {})), None)


def frame(found: dict, name: str) -> dict:
    rows = found["input"]["candles"][name]
    return {"frame": name, "t": [sh.stamp(t) for t in found["times"][name]],
            **{key: [row[i] for row in rows] for i, key in enumerate("ohlcv")}}


def market_row(market: str, found: dict) -> dict:
    facts, closes = found["facts"], [row[3] for row in found["input"]["candles"]["1h"]]
    return {"id": market, "name_key": f"market_{market}", "kind": KIND, "price": facts["price"], "decimals": facts["decimals"],
            "price_at": sh.stamp(facts["price_at"]), "change_percent": round(100 * (closes[-1] / closes[-25] - 1), 2),
            "frames": [frame(found, name) for name in STEPS],
            **({"daily": {"t": [sh.stamp(t) for t, _ in found["daily"]], "c": [close for _, close in found["daily"]]}} if "daily" in found else {})}


def marked_candle(found: dict, level: float | None) -> int:
    rows = found["input"]["candles"][MARKED]
    if level is None:
        return len(rows) - 1
    apart = [max(low - level, level - high, 0) for _, high, low, *_ in rows]
    return max(i for i, gap in enumerate(apart) if gap == min(apart))


def shown_candle(found: dict, level: float | None, latest: dict) -> int:
    moment = found["times"][MARKED][marked_candle(found, level)]
    return max(bisect_right(latest["times"][MARKED], moment) - 1, 0)


def reasons(ident: str, found: dict, latest: dict) -> list[dict]:
    return [{"id": f"{ident}-{i}", "kind": r["kind"], "candle": shown_candle(found, r["level"], latest), "against": r["against"],
             **({"level": r["level"]} if r["level"] is not None else {}), **{k: r[k] for k in ("short", "title", "detail")}}
            for i, r in enumerate(found["reasons"])]


def measured(said: str, track: dict, state: dict, first: float) -> str:
    if state["state"] != "passed" or said == "low":
        return "low"
    rows = [(i, r["r"]) for i, r in in_order(track["ideas"], track["results"]) if i["said"] == said]
    if not rows:
        return "low"
    start = start_of_day(first)
    limit = intervals(rows, start, int((max(i["made"] for i, _ in rows) - start) // DAY) + 1)["plain"]
    for level in ("high", "medium"):
        rule = RULES["confidence"][level]
        if limit and len(rows) >= rule["closed"] and limit[0] > rule["above"]:
            return level
    return "low"


def proof(idea: dict) -> dict:
    return {**{k: idea[k] for k in ("hash", "salt", "model", "prompt", "rules", "input_hash")}, "made_unix": idea["made"]}


def levels(idea: dict) -> dict:
    return {"id": idea["id"], "market_id": idea["market"], "direction": idea["side"], "entry_low": idea["entry_low"],
            "entry_high": idea["entry_high"], "invalidation": idea["stop"], "targets": idea["targets"],
            "published_at": sh.stamp(idea["made"]), "valid_until": sh.stamp(idea["until"]), "price_when_made": idea["price"],
            "proof": proof(idea)}


def setup(idea: dict, found: dict, latest: dict, result: dict, confidence: str) -> dict:
    listed = reasons(idea["id"], found, latest)
    facts = found["facts"]
    return {**levels(idea), "confidence": confidence, "level_decimals": facts["decimals"], "engine_version": ENGINE,
            "state": result["state"], "reasons": listed, "reason_against": next(r for r in listed if r["against"]),
            "change_mind": found["change"], "watch_next": found["watch"],
            "sources": {"count": 2, "gap_percent": found["second_gap_percent"], "price_at": sh.stamp(facts["price_at"]),
                        "price_age_minutes": round((idea["made"] - facts["price_at"]) / 60)}}


def watching(day: str, market: str, found: dict) -> dict:
    optional = {k: found[k] for k in ("buy_above", "sell_below") if found[k] is not None}
    return {"id": f"{day}-{market}", "market_id": market, **optional, "need": found["watch"], "title": QUIET, "detail": found["change"]}


def results(track: dict, gone: set[str]) -> dict[str, list]:
    out: dict[str, list] = {"results": [], "never_entered": []}
    for idea, result in zip(track["ideas"], track["results"]):
        if result["state"] in OPEN_STATES:
            continue
        row = {**levels(idea), "closed_at": sh.stamp(result["closed_at"]), "live": True, "withdrawn": idea["id"] in gone,
               "engine_version": ENGINE}
        if result["state"] == "closed":
            out["results"].append({**row, "won": result["won"], "change_percent": round(result["change_percent"], 2),
                                   "result_in_risk": round(result["r"], 3), "closed_by": result["reason"]})
        else:
            out["never_entered"].append(row)
    return out


def rounded(found: dict) -> dict:
    return {k: round(v, 3) if isinstance(v, float) else v for k, v in found.items()}


def stats_row(ident: str, track: dict, records: list[dict], market: str | None = None, held: dict | None = None) -> dict:
    return rounded({"id": ident, **({"market_id": market} if market else {}), **track["summary"], "live": True,
                    "from": sh.stamp(records[0]["made"]), "to": sh.stamp(records[-1]["made"]),
                    **({f"holding_{k}": v for k, v in held.items()} if held else {})})


def follow(every: list[dict], ideas: list[dict]) -> dict:
    return sh.tracked(ideas, sh.known_candles(every), every[-1]["as_of"], sh.settled_in(every))


def of_market(track: dict, market: str) -> dict:
    pairs = [(i, r) for i, r in zip(track["ideas"], track["results"]) if i["market"] == market]
    ideas, results = [i for i, _ in pairs], [r for _, r in pairs]
    return {"ideas": ideas, "results": results, "summary": summary(ideas, results)}


def all_stats(records: list[dict], track: dict, candles: dict) -> list[dict]:
    first = records[0]["made"]
    return [stats_row("all", track, records),
            *(stats_row(m, of_market(track, m), records, m, holding(m, rows, first)) for m, rows in sorted(candles.items()))]


def compared(every: list[dict], records: list[dict], track: dict, candles: dict) -> dict:
    as_of, slots, pairs = every[-1]["as_of"], sh.slots_of(records), in_order(track["ideas"], track["results"])
    chance = [random_result(i, candles[i["market"]], slots[i["market"]], as_of) for i, _ in pairs]
    return {"simple_rules": [stats_row(name, follow(every, sh.simple_ideas_of(records, name)), records) for name in sh.BASELINES],
            "random_entries": {"closed": len(chance), "total": round(sum(chance), 3)},
            "doing_nothing": {"closed": 0, "total": 0}, "live": True}


def outcomes(records: list[dict]) -> dict:
    found = [m["outcome"] for r in records for m in r["markets"].values()]
    return {name.replace(" ", "_"): found.count(name) for name in (*sh.ASKED, "open", "cap", "no time", "source problem")}


def record_of(records: list[dict], state: dict) -> dict:
    return {"engine_version": ENGINE, "days": len(records), "days_missed": sh.days_missed(records),
            "days_lost": len({day for body in records for day in body["lost"] if day > records[0]["day"]}), "decisions": outcomes(records),
            "gate": {k: state[k] for k in ("state", "looks", "paused", "next_look")},
            "rules": {"looks_after_days": GATE["look_days"], "least_closed": GATE["min_closed"],
                      "closed_needed": {str(edge): needed(float(edge)) for edge in RULES["size"]["needed"]},
                      "confidence": {level: RULES["confidence"][level] for level in ("medium", "high")}},
            "first_day": iso_day(records[0]["made"])}


def ideas_doc(every: list[dict], now: float) -> dict:
    records = sh.current(every, ENGINE)
    candles, latest = sh.known_candles(every), every[-1]
    track, state = follow(every, sh.ideas_of(records)), latest["gate"]
    gone = {ident for r in every for ident in r["withdrawn"]}
    made_in = {r["day"]: r["markets"] for r in records}
    current = [(i, r) for i, r in zip(track["ideas"], track["results"]) if r["state"] in OPEN_STATES and i["id"] not in gone and i["until"] > now
               and "facts" in latest["markets"][i["market"]]]
    asked = any(m["outcome"] in sh.ASKED for r in records for m in r["markets"].values())
    shown = is_fresh(latest, now) and state["state"] == "passed" and not state["paused"]
    setups = [setup(i, made_in[i["day"]][i["market"]], latest["markets"][i["market"]], r, measured(i["said"], track, state, records[0]["made"]))
              for i, r in current] if shown else []
    return {"generated_at": sh.stamp(latest["made"]), "setups": setups,
            "watching": [watching(latest["day"], m, found) for m, found in latest["markets"].items() if shown and found["outcome"] == "none"],
            **(results(track, gone) if state["state"] == "passed" else {"results": [], "never_entered": []}), "open_count": len(track["ideas"]) - sum(r["state"] not in OPEN_STATES for r in track["results"]),
            "withdrawn_count": sum(i["id"] in gone for i in track["ideas"]), "recent_poor": track["summary"]["recent_poor"],
            "result_stats": all_stats(records, track, candles), "compared_with": compared(every, records, track, candles),
            "past_tests": [rounded({**p, "from": sh.stamp(p["from"]), "to": sh.stamp(p["to"])}) for p in latest["past"]],
            "earlier_records": earlier(every), "record": record_of(records, state), "how_it_works": HOW if asked else HOW_FREE,
            "markets": [market_row(m, found) for m in sorted(candles) if (found := newest(records, m))]}


def earlier(every: list[dict]) -> list[dict]:
    groups = [list(rows) for _, rows in groupby(every, key=itemgetter("engine"))]
    return [stats_row(f"{rows[0]['engine']}-{rows[0]['day']}", follow(every, sh.ideas_of(rows)), rows) for rows in groups[:-1]]


def size_helper(market: str, facts: dict) -> dict:
    stop = facts["price"] - EXAMPLE["stop_atr"] * facts["atr_day"]
    example = position_size(market, EXAMPLE["account"], EXAMPLE["risk_percent"], facts["price"], stop)
    return {"inputs": ["account", "risk_percent", "entry", "stop"], "cost_side": costs_of(market)["side"],
            "formula": "units = min(account * risk_percent / 100 / (abs(entry - stop) + cost_side * (entry + stop)), "
                       "account / (entry * (1 + cost_side)))",
            "example": rounded({"account": EXAMPLE["account"], "risk_percent": EXAMPLE["risk_percent"], "entry": facts["price"],
                                "stop": round(stop, facts["decimals"]), **example})}


def facts_row(market: str, found: dict) -> dict:
    facts = found["facts"]
    move = facts["biggest_move"]
    checks = found["checks"]
    return {"market_id": market, "name": NAMES.get(market, market), "price": facts["price"], "price_at": sh.stamp(facts["price_at"]),
            "decimals": facts["decimals"], "key_levels": facts["levels"], "usual_move": facts["usual_move"],
            "expected_range": facts["expected_range"],
            "biggest_move": {**move, "from": sh.stamp(move["from"]), "to": sh.stamp(move["to"]),
                             "news_at_that_time": [{"id": n["id"], "seen_at": sh.stamp(n["seen"]), "title": {k: n[k] for k in ("en", "fa")}}
                                                   for n in found["news"] if n["en"] and n["fa"]]},
            "position_size": size_helper(market, facts),
            "checks": {**checks, "live": False, "from": sh.stamp(checks["from"]), "to": sh.stamp(checks["to"])}}


def facts_doc(records: list[dict], now: float) -> dict:
    latest = records[-1]
    rows = sorted(latest["markets"].items()) if is_fresh(latest, now) else []
    return {"generated_at": sh.stamp(latest["made"]),
            "markets": [facts_row(m, found) for m, found in rows if "facts" in found]}


def documents(env, records: list[dict], now: float) -> dict[str, dict]:
    build = {IDEAS: ideas_doc, FACTS: facts_doc}
    ready = {IDEAS: bool(sh.current(records, ENGINE)), FACTS: bool(records)}
    return {name: build[name](records, now) for name, switch in SWITCHES.items() if env.get(switch) == "on" and ready[name]}


def state_keys(env) -> tuple[bytes, ...]:
    return headline_log.state_keys({headline_log.STATE_ENV: env.get(headline_log.STATE_ENV)}, sh.INFO)


def held(state_dir, keys) -> dict:
    try:
        return dr.opened((Path(state_dir) / STORED).read_bytes(), keys, FIELDS)
    except Exception:
        return {"day": None, "wanted": [], "documents": {}}


def publish(out: Path, state_dir, write, sealer, load=None) -> None:
    copy = held(state_dir or "", state_keys(os.environ))
    made = copy["documents"] if copy["day"] and copy["day"] >= sh.day_of(time.time() - DAY - 6 * HOUR) else {}
    for name in SWITCHES:
        if name in made:
            if load is None or load(name) != made[name]:
                write(name, made[name])
        else:
            for path in (name, *([sealer.opaque_path(name)] if sealer else [])):
                (out / path).unlink(missing_ok=True)


def main(env=None, log=print, now=None, hub=None) -> int:
    env, now = os.environ if env is None else env, now or time.time()
    keys, path = state_keys(env), dr.STATE / STORED
    wanted = sorted(name for name, switch in SWITCHES.items() if env.get(switch) == "on")
    if not keys or not wanted:
        path.unlink(missing_ok=True)
        log("suggestion documents: off")
        return 0
    before = held(dr.STATE, keys)
    if (before["day"], before["wanted"]) == (sh.day_of(now), wanted):
        log("suggestion documents: already made today")
        return 0
    if not set(before["wanted"]) <= set(wanted):
        path.unlink()
    try:
        hub = hub or dr.GitHub(env)
        newest_item = [i["id"] for i in sh.own_items(hub, sh.ARTIFACT)[-1:]]
        if (before.get("newest"), before["wanted"]) == (newest_item, wanted) and now - before.get("at", 0) < HOUR:
            log("suggestion documents: nothing new")
            return 0
        _, records = sh.loaded(hub, keys)
        body = {"day": max((r["day"] for r in records), default=None), "wanted": wanted, "documents": documents(env, records, now),
                "newest": newest_item, "at": now}
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, dr.sealed(body, keys))
    except Exception as e:
        log(f"::warning::suggestion documents: not made ({type(e).__name__})")
        return 1
    log(f"suggestion documents: {len(body['documents'])} made")
    return 0


if __name__ == "__main__":
    sys.exit(main())
