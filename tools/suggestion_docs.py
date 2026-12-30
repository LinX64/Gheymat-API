#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from statistics import fmean
from threading import Thread
from time import monotonic

import requests

import crypto_history
import day_record as dr
import endpoints
import headline_log
import suggestion_history as sh
import suggestion_market as sm
from archive_store import write_atomic
from suggestion_ask import ENGINE
from suggestion_facts import position_size
from suggestion_market import NAMES
from suggestion_record import PROOF
from suggestion_score import (DAY, GATE, HOUR, OPEN_STATES, RULES, SCORE, costs_of, first_hour, holding, in_order, iso_day, needed,
                              random_result, reached, score, summary, whole_hour)
from times import parsed

IDEAS, FACTS = "v1/invest/suggestions", "v1/invest/facts"
SWITCHES = {IDEAS: "SUGGESTIONS_SHOW", FACTS: "SUGGESTION_FACTS_SHOW"}
STORED, FIELDS = "invest.bin", frozenset({"day", "wanted", "documents"})
STEPS = {"1h": HOUR, "4h": 4 * HOUR, "1d": DAY}
KIND = "crypto"
FRESH_HOURS = 26
ANSWER_HOURS = 72
LAYOUT = 2
EXAMPLE = {"account": 1000.0, "risk_percent": SCORE["risk_percent"], "stop_atr": 1.5}
WORDING = "w2"
APPROVAL = re.compile(rf"unproven:{WORDING}:(?:owner|legal):(\d{{4}}-\d{{2}}-\d{{2}})")
CHECK_WAIT, CHECK_LIMIT = 3, 4
NO_RANDOM_DAY = (0.0, 0.0)
ANALYSTS, TRACKS = ("chart", "news"), ("chart", "news", "both")
SIDES = {"up": "buy", "down": "sell"}
STATES = {"idea": "idea", "still_open": "idea", "disagree": "disagree", "quiet": "quiet", "no_room": "quiet"}
PRICED = ("entry_low", "entry_high", "targets")
HOW = [
    {"en": "Each morning the same AI model is asked twice, separately: once with only the price chart and once with only the news. "
           "If the chart answer has a card text that cannot be shown, the chart may be asked once more.",
     "fa": "هر صبح از یک مدل هوش مصنوعی دو بار و جداگانه پرسیده می‌شود: یک بار فقط با نمودار قیمت و یک بار فقط با خبرها. "
           "اگر متن کارت در پاسخ نمودار قابل نمایش نباشد، ممکن است نمودار یک بار دیگر پرسیده شود."},
    {"en": "An idea is made only when both give the same direction. Code sets the prices, never the AI.",
     "fa": "ایده فقط وقتی ساخته می‌شود که هر دو یک جهت بدهند. قیمت‌ها را برنامه تعیین می‌کند، نه هوش مصنوعی."},
    {"en": "Each idea is stored with a fixed hash before its result is known. Nothing is changed later.",
     "fa": "هر ایده پیش از روشن شدن نتیجه با یک اثر انگشت ثابت ذخیره می‌شود و بعد تغییر نمی‌کند."},
    {"en": "Costs are taken off. If the wrong price and the target are hit in one hour, it counts as a loss.",
     "fa": "هزینه‌ها کم می‌شود. اگر قیمت نادرستی ایده و هدف در یک ساعت لمس شوند، زیان حساب می‌شود."},
    {"en": "Most ideas end after five days without reaching either. Losses and withdrawn ideas stay in the record.",
     "fa": "بیشتر ایده‌ها پس از پنج روز و بدون رسیدن به هیچ‌کدام تمام می‌شوند. زیان‌ها و ایده‌های پس‌گرفته‌شده می‌مانند."},
    {"en": "Written by AI, not advice. No person checks it. You can lose all your money.",
     "fa": "این را هوش مصنوعی نوشته است و توصیه نیست. کسی آن را بررسی نمی‌کند. ممکن است همه پولتان را از دست بدهید."},
]
STOPPED = {"en": "The method did not work. No new ideas are made.", "fa": "این روش کار نکرد. ایده تازه‌ای ساخته نمی‌شود."}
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


def chances(every: list[dict], track: dict, candles: dict) -> dict[str, tuple[float, float]]:
    as_of, slots = every[-1]["as_of"], sh.slots_of(every)
    return {i["id"]: random_result(i, candles[i["market"]], slots[i["market"]], as_of)
            for i, _ in in_order(track["ideas"], track["results"])}


def compared(every: list[dict], records: list[dict], track: dict, random_days: dict) -> dict:
    chance = [random_days[i["id"]][0] for i, _ in in_order(track["ideas"], track["results"])]
    return {"simple_rules": [stats_row(name, follow(every, sh.simple_ideas_of(records, name)), records) for name in sh.BASELINES],
            "random_entries": {"closed": len(chance), "total": round(sum(chance), 3)},
            "doing_nothing": {"closed": 0, "total": 0}, "live": True}


def outcomes(records: list[dict]) -> dict:
    found = [m["outcome"] for r in records for m in r["markets"].values()]
    return {name.replace(" ", "_"): found.count(name) for name in (*sh.ASKED, "off", "no_data", "cap", "no time", "source problem")}


def record_of(records: list[dict], state: dict) -> dict:
    return {"engine_version": ENGINE, "days": len(records), "days_missed": sh.days_missed(records),
            "days_lost": len({day for body in records for day in body["lost"] if day > records[0]["day"]}), "decisions": outcomes(records),
            "gate": {k: state[k] for k in ("state", "looks", "paused", "next_look")},
            "rules": {"looks_after_days": GATE["look_days"], "least_closed": GATE["min_closed"],
                      "closed_needed": {str(edge): needed(float(edge)) for edge in RULES["size"]["needed"]}},
            "first_day": iso_day(records[0]["made"])}


def approved(env, now: float) -> bool:
    found = APPROVAL.fullmatch(env.get("SUGGESTIONS_MODE") or "")
    try:
        return bool(found and date.fromisoformat(found[1]) <= date.fromisoformat(iso_day(now)))
    except ValueError:
        return False


def unpriced(row: dict) -> None:
    for name in PRICED:
        row.pop(name, None)
    row["proof"] = {"hash": row["proof"]["hash"]}


def named_gone(env) -> set[str]:
    return set((env.get("SUGGESTIONS_WITHDRAWN") or "").replace(",", " ").split())


def restrict(doc: dict, env, now: float, sealed_gone: frozenset = frozenset()) -> dict:
    found = doc.get("analysts")
    if not found:
        return doc
    if not approved(env, now):
        found.update(mode="gate", verdicts=[], ideas=[], results=[])
        doc["how_it_works"] = HOW_FREE
    gone = sealed_gone | named_gone(env)
    for idea in found["ideas"]:
        if idea["id"] in gone:
            unpriced(idea)
            idea["state"] = "withdrawn"
    for result in found["results"]:
        result["withdrawn"] = result["withdrawn"] or result["id"] in gone
        if result["withdrawn"] and "proof" in result:
            result["proof"] = {"hash": result["proof"]["hash"]}
    return doc


def expire(doc: dict, now: float) -> None:
    found = doc.get("analysts")
    if not found:
        return
    if now - parsed(doc["generated_at"]).timestamp() > FRESH_HOURS * HOUR:
        found.update(verdicts=[], ideas=[])
    found["ideas"] = [idea for idea in found["ideas"] if parsed(idea["valid_until"]).timestamp() > now]


def open_ideas(every: list[dict], now: float) -> list[tuple[dict, str]]:
    if not is_fresh(every[-1], now):
        return []
    track = follow(every, sh.ideas_of(every))
    return [(i, r["state"]) for i, r in zip(track["ideas"], track["results"]) if r["state"] in OPEN_STATES and i["until"] > now]


def public_idea(idea: dict, state: str) -> dict:
    row = {"id": idea["id"], "market_id": idea["market"], "direction": idea["side"], "state": state, "entry_low": idea["entry_low"],
           "entry_high": idea["entry_high"], "invalidation": idea["stop"], "targets": idea["targets"],
           "published_at": sh.stamp(idea["made"]), "valid_until": sh.stamp(idea["until"]), "seen": None,
           "proof": {"hash": idea["hash"], "salt": idea["salt"]}}
    if idea["side"] == "sell":
        unpriced(row)
    return row


def sources_of(inputs: list[str], news: dict) -> list[dict]:
    return [{"name": news["outlets"][i], "url": news["links"][i], "at": sh.stamp(news["times"][i]),
             "state_media": i in news["state_media"]} for i in inputs if i in news.get("outlets", {})]


def view_of(view: dict | None, news: dict | None = None, weak: bool = True) -> dict | None:
    if not view or "failed" in view:
        return None
    if view["direction"] != "nothing" and (view.get("why") or not (weak or view["counts"])):
        return {"direction": "nothing", "line": None, "reasons": [], "change": None}
    reasons = [{"against": r["against"], "text": r["text"],
                **({} if news is None else {"sources": sources_of(r["inputs"], news)})} for r in view["reasons"]]
    return {"direction": view["direction"], "line": view["line"], "reasons": reasons, "change": view["change"]}


def state_of(found: dict, side: str | None, weak: bool) -> str:
    if found["outcome"] == "still_open" and side and SIDES[found["chart"]["direction"]] != side:
        return "quiet"
    if found["outcome"] == "quiet" and weak:
        leans = {(view_of(found.get(name)) or {}).get("direction", "nothing") for name in ANALYSTS}
        if leans == set(SIDES):
            return "disagree"
        return "quiet" if "nothing" in leans or side and SIDES[min(leans)] != side else "idea"
    return STATES.get(found["outcome"], "failed")


def last_answer(every: list[dict], market: str, now: float, standing: set[str]) -> dict:
    latest = every[-1]
    if any(found.get("why") == "checkpoint" for found in latest["markets"].values()):
        return latest
    for body in reversed(every):
        outcome = body["markets"].get(market, {}).get("outcome")
        over = body is not latest and STATES.get(outcome) == "idea" and market not in standing
        if outcome in STATES and not over and now - body["made"] <= ANSWER_HOURS * HOUR:
            return body
    return latest


def verdicts(every: list[dict], now: float, open_sides: dict[str, str], standing: set[str]) -> list[dict]:
    if not is_fresh(every[-1], now) or not any(map(sh.asked, every)):
        return []
    told = {market: last_answer(every, market, now, standing) for market in sorted(every[-1]["markets"])}
    return [{"market_id": market, "judged_at": sh.stamp(body["made"]),
             "state": state_of(found, open_sides.get(market), weak and body is every[-1]),
             "chart": view_of(found.get("chart"), weak=weak), "news": view_of(found.get("news"), body.get("news", {}), weak)}
            for market, body in told.items() for found, weak in [(body["markets"][market], body["engine"] == ENGINE)]]


def proof_of(idea: dict) -> dict:
    return {"hash": idea["hash"], **{name: idea[name] for name in PROOF}}


def closed_ideas(every: list[dict]) -> list[dict]:
    known = sh.settled_in(every)
    pairs = [(body["engine"], idea, known[idea["id"]]) for body in every for idea in sh.ideas_of([body]) if idea["id"] in known]
    return [{**rounded({"id": idea["id"], "market_id": idea["market"], "engine_version": engine, "model": idea["model"],
                        "closed_at": sh.stamp(r["closed_at"]), "closed_by": r["reason"], "result_in_risk": r["r"],
                        "change_percent": r["change_percent"], "won": r["won"], "withdrawn": False}), "proof": proof_of(idea)}
            for engine, idea, r in sorted(pairs, key=lambda p: p[2]["closed_at"]) if r["state"] == "closed"]


def valid_views(records: list[dict]) -> list[tuple[float, str, dict]]:
    return [(body["made"], market, found) for body in records for market, found in body["markets"].items()
            if all("failed" not in found.get(name, {"failed": None}) for name in ANALYSTS)]


def leans(found: dict) -> dict[str, str]:
    out = {name: found[name]["direction"] for name in ANALYSTS if found[name]["counts"]}
    if len(out) == len(ANALYSTS) and len(set(out.values())) == 1:
        out["both"] = out["chart"]
    return out


def track_ideas(views: list, name: str) -> list[dict]:
    out = []
    for made, market, found in views:
        direction = leans(found).get(name)
        idea = direction and sh.levels(market, SIDES[direction], found["facts"]["price"], found["facts"]["atr_day"], made)
        if idea:
            out.append({**idea, "id": f"{name}-{market}-{int(made)}"})
    return out


def track_row(name: str, track: dict) -> dict:
    ideas, results = track["ideas"], track["results"]
    ends = [r.get("reason") for r in results]
    return rounded({"id": name, "entries": len(ideas), **{k: track["summary"][k] for k in ("closed", "mean", "total")},
                    "won": sum(r.get("won", False) for r in results),
                    **{k: ends.count(k) for k in ("target", "stop", "expired", "unknown")},
                    "up": sum(i["side"] == "buy" for i in ideas),
                    "from": sh.stamp(ideas[0]["made"]) if ideas else None, "to": sh.stamp(ideas[-1]["made"]) if ideas else None})


def followed(views: list, name: str, frame: str, back: int) -> float | None:
    hits = [(found[name]["direction"] == "up") == (rows[-1][3] > rows[-1 - back][3])
            for _, _, found in views if found[name]["counts"] for rows in [found["input"]["candles"][frame]]]
    return round(fmean(hits), 3) if hits else None


def went_wrong(made: float, market: str, found: dict, candles: dict) -> bool:
    later = candles.get(market, {}).get(whole_hour(made) + (RULES["levels"]["hours"] - 1) * HOUR)
    direction = leans(found).get("both")
    return bool(later and direction) and (later[3] - found["facts"]["price"]) * (1 if direction == "up" else -1) < 0


def agreement(records: list[dict], views: list, candles: dict) -> dict:
    said = [leans(found) for _, _, found in views]
    by_chance = sum(sum(s.get("chart") == d for s in said) * sum(s.get("news") == d for s in said) for d in SIDES)
    return {"days": len(views), "same": sum("both" in s for s in said),
            "expected_by_chance": round(by_chance / len(views), 2) if views else None,
            "both_wrong": sum(went_wrong(*view, candles) for view in views),
            "follows_last_day": {name: followed(views, name, "1h", 24) for name in ANALYSTS},
            "follows_last_5_days": {name: followed(views, name, "1d", 5) for name in ANALYSTS},
            "failed": {name: sum("failed" in found.get(name, {}) for body in records for found in body["markets"].values())
                       for name in ANALYSTS}}


def chance_row(found: list[tuple[float, float]]) -> dict:
    return {"closed": len(found), "mean": round(fmean(m for m, _ in found), 3) if found else None,
            "won_percent": round(100 * fmean(s for _, s in found), 1) if found else None}


def analysts(every: list[dict], records: list[dict], random_days: dict, candles: dict, now: float, gone: frozenset) -> dict:
    views, still = valid_views(records), open_ideas(every, now)
    compared_days = [days for days in random_days.values() if days != NO_RANDOM_DAY]
    return {"mode": "unproven", "first_day": next((iso_day(r["made"]) for r in every if sh.asked(r)), None),
            "checked_at": None, "verdicts": verdicts(every, now, {idea["market"]: idea["side"] for idea, _ in still},
                                                     {idea["market"] for idea, _ in still if idea["id"] not in gone}),
            "ideas": [public_idea(*found) for found in still], "results": closed_ideas(every),
            "sealed": [{"at": sh.stamp(i["made"]), "hash": i["hash"]} for i in sh.ideas_of(every)],
            "tracks": [track_row(name, follow(every, track_ideas(views, name))) for name in TRACKS],
            "random_days": chance_row(compared_days), "agreement": agreement(records, views, candles),
            "engines_tried": len({r["engine"] for r in every if sh.asked(r)})}


def how_it_works(records: list[dict]) -> list[dict]:
    stopped = any(found.get("why") == "checkpoint" for found in records[-1]["markets"].values())
    return [*([STOPPED] if stopped else []), *(HOW if any(map(sh.asked, records)) else HOW_FREE)]


def ideas_doc(every: list[dict], now: float, env=None) -> dict:
    records = sh.current(every, ENGINE) or [{**r, "markets": {}, "baselines": []} for r in every if r["engine"] == every[-1]["engine"]]
    candles, latest = sh.known_candles(every), every[-1]
    track, state = follow(every, sh.ideas_of(records)), latest["gate"]
    gone = frozenset(ident for r in every for ident in r["withdrawn"])
    random_days = chances(every, follow(every, sh.ideas_of(every)), candles)
    doc = {"generated_at": sh.stamp(latest["made"]), "setups": [], "watching": [], "results": [], "never_entered": [],
            "open_count": len(track["ideas"]) - sum(r["state"] not in OPEN_STATES for r in track["results"]),
            "withdrawn_count": sum(i["id"] in gone for i in track["ideas"]), "recent_poor": track["summary"]["recent_poor"],
            "result_stats": all_stats(records, track, candles), "compared_with": compared(every, records, track, random_days),
            "past_tests": [rounded({**p, "from": sh.stamp(p["from"]), "to": sh.stamp(p["to"])}) for p in latest["past"]],
            "earlier_records": earlier(every), "record": record_of(records, state),
            "how_it_works": how_it_works(every), "analysts": analysts(every, records, random_days, candles, now, gone | named_gone(env or {})),
            "markets": [market_row(m, found) for m in sorted(candles) if (found := newest(every, m))]}
    return restrict(doc, env or {}, now, gone)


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
                                                   for n in found.get("move_news", found.get("news")) if n["en"] and n["fa"]]},
            "position_size": size_helper(market, facts),
            "checks": {**checks, "live": False, "from": sh.stamp(checks["from"]), "to": sh.stamp(checks["to"])}}


def facts_doc(records: list[dict], now: float) -> dict:
    latest = records[-1]
    rows = sorted(latest["markets"].items()) if is_fresh(latest, now) else []
    return {"generated_at": sh.stamp(latest["made"]),
            "markets": [facts_row(m, found) for m, found in rows if "facts" in found]}


def documents(env, records: list[dict], now: float) -> dict[str, dict]:
    build = {IDEAS: lambda: ideas_doc(records, now, env), FACTS: lambda: facts_doc(records, now)}
    return {name: build[name]() for name, switch in SWITCHES.items() if env.get(switch) == "on" and records}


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


def hourly(http, market: str, now: float) -> dict:
    try:
        answer = http.get(endpoints.CANDLES_FIRST, params={"pair": crypto_history.PAIRS[market], "interval": HOUR // 60},
                          timeout=CHECK_WAIT)
        return sm.parse_first(answer.json(), HOUR, now)
    except Exception:
        return {}


def hit(idea: dict, candles: dict, as_of: int) -> dict | None:
    found = score(idea, candles, as_of)
    what = found.get("reason")
    if found["state"] == "never_entered" and found["closed_at"] < idea["until"]:
        what = "stop" if reached(idea, candles[found["closed_at"] - HOUR], idea["stop"], stop=True) else "target"
    return {"what": what, "at": sh.stamp(found["closed_at"])} if what in ("stop", "target") else None


def asked_within(http, markets: list[str], now: float) -> dict:
    found = dict.fromkeys(markets, {})

    def one(market: str) -> None:
        found[market] = hourly(http, market, now)

    threads = [Thread(target=one, args=(market,), daemon=True) for market in markets]
    for thread in threads:
        thread.start()
    end = monotonic() + CHECK_LIMIT
    for thread in threads:
        thread.join(max(0, end - monotonic()))
    return dict(found)


def check(copy: dict, http, now: float) -> None:
    as_of, found = whole_hour(now), copy["documents"].get(IDEAS, {}).get("analysts")
    rows = {row["id"]: row for row in found["ideas"]} if found else {}
    shown = [i for i in copy.get("open", []) if i["id"] in rows]
    ideas = [i for i in shown if first_hour(i["made"]) < as_of]
    if not ideas or copy.get("checked") == as_of:
        return
    candles = asked_within(http, sorted({i["market"] for i in ideas}), now)
    for idea in ideas:
        rows[idea["id"]]["seen"] = rows[idea["id"]]["seen"] or hit(idea, candles[idea["market"]], as_of)
    if len(ideas) == len(shown) and all(as_of - HOUR in hours for hours in candles.values()):
        found["checked_at"] = sh.stamp(as_of)
    copy["checked"] = as_of


def carried(made: dict, before: dict) -> dict:
    new, old = (docs.get(IDEAS, {}).get("analysts") for docs in (made, before["documents"]))
    if not (new and old):
        return {}
    seen = {row["id"]: row["seen"] for row in old["ideas"]}
    for row in new["ideas"]:
        row["seen"] = seen.get(row["id"])
    new["checked_at"] = old["checked_at"]
    return {"checked": before["checked"]} if old["ideas"] and "checked" in before else {}


def rebuilt(env, hub, keys, before: dict, wanted: list[str], now: float) -> dict:
    _, records = sh.loaded(hub, keys)
    made = documents(env, records, now)
    return {**carried(made, before), "day": max((r["day"] for r in records), default=None), "wanted": wanted,
            "approved": approved(env, now), "layout": LAYOUT, "documents": made,
            "open": [idea for idea, _ in open_ideas(records, now)] if records else []}


def refresh(copy: dict, keys, env, http, now: float, log) -> None:
    if IDEAS not in copy["documents"]:
        return
    def keep(stored: str) -> str:
        if json.dumps(copy) != stored:
            write_atomic(dr.STATE / STORED, dr.sealed(copy, keys))
        return json.dumps(copy)

    stored = json.dumps(copy)
    if copy.get("approved") and not approved(env, now):
        copy["approved"] = None
    restrict(copy["documents"][IDEAS], env, now)
    expire(copy["documents"][IDEAS], now)
    stored = keep(stored)
    try:
        check(copy, http, now)
    except Exception:
        log("::warning::suggestion documents: open ideas not checked")
    keep(stored)


def main(env=None, log=print, now=None, hub=None, http=requests) -> int:
    env, now = os.environ if env is None else env, now or time.time()
    keys, path = state_keys(env), dr.STATE / STORED
    wanted = sorted(name for name, switch in SWITCHES.items() if env.get(switch) == "on")
    if not keys or not wanted:
        path.unlink(missing_ok=True)
        log("suggestion documents: off")
        return 0
    before = held(dr.STATE, keys)
    if not set(before["wanted"]) <= set(wanted):
        path.unlink()
        before = held(dr.STATE, keys)
    refresh(before, keys, env, http, now, log)
    if (before["day"], before["wanted"], before.get("approved"), before.get("layout")) == (sh.day_of(now), wanted, approved(env, now), LAYOUT):
        log("suggestion documents: already made today")
        return 0
    try:
        hub = hub or dr.GitHub(env)
        newest_item = [i["id"] for i in sh.own_items(hub, sh.ARTIFACT)[-1:]]
        if ((before.get("newest"), before["wanted"], before.get("approved"), before.get("layout"))
                == (newest_item, wanted, approved(env, now), LAYOUT)
                and now - before.get("at", 0) < HOUR):
            log("suggestion documents: nothing new")
            return 0
        body = {**rebuilt(env, hub, keys, before, wanted, now), "newest": newest_item, "at": now}
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, dr.sealed(body, keys))
    except Exception as e:
        log(f"::warning::suggestion documents: not made ({type(e).__name__})")
        return 1
    log(f"suggestion documents: {len(body['documents'])} made")
    refresh(body, keys, env, http, now, log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
