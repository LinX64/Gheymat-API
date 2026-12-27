from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import gheymat_news
from suggestion_score import DAY, HOUR, RULES

AGREEMENT = RULES["agreement"]
SOURCES_ENV = "SUGGESTION_NEWS_SOURCES"
EVENTS_FILE = Path(__file__).resolve().parent / "invest_events.json"
COIN = re.compile(
    r"\b(?:bitcoins?|btc|ethereum|ether|eth|solana|sol|xrp|ripple|cryptos?|cryptocurrency|cryptocurrencies|altcoins?)\b|"
    r"بیت ?کوین|اتریوم|سولانا|ریپل|رمز ?ارز|ارز دیجیتال|کریپتو|\bاتر\b", re.IGNORECASE)
MOVE = re.compile(
    r"\b(?:prices?|surg(?:es?|ed|ing)|soar\w*|jump\w*|rall(?:y|ies|ied|ying)|climb\w*|gain(?:s|ed|ing)?|ris(?:e|es|en|ing)|rose|"
    r"slid(?:e|es|ing)?|fall(?:s|en|ing)?|fell|drop(?:s|ped|ping)?|plung\w*|tumbl\w*|crash\w*|sink(?:s|ing)?|sank|slump\w*|"
    r"dip(?:s|ped|ping)?|los(?:es|s|ses|ing)|lost|rebound\w*|hits?|tops?|breaks?|above|below|spik(?:es?|ed|ing)|tank(?:s|ed|ing)?|sell[- ]?offs?|"
    r"declin\w*|higher|lower|slip(?:s|ped|ping)?|plummet\w*|retreat\w*|reclaim\w*|recover\w*|hover\w*|pump(?:s|ed|ing)?|"
    r"dump(?:s|ed|ing)?|(?:highest|lowest)(?!-| (?:court|rank))|(?:new|record|all[- ]time|month|week|year|day) (?:high|low)s?|(?:high|low)s? since|"
    r"peak(?:s|ed|ing)?(?! bod)|bounc(?:es?|ed|ing)|(?:mov(?:es?|ed|ing)|edg(?:es?|ed|ing)|inch(?:es|ed|ing)?) (?:up|down)|"
    r"(?:(?:weaken|strengthen)(?:s|ed|ing)?|weaker|stronger)(?=$|[,.:;!?]| (?:to|against|as|after|amid|on|by|past)\b)|"
    r"(?:four|five|six|seven)[- ]figures?)\b|\bat(?= (?:\d{1,3},\d{3}|(?!(?:19|20)\d\d\b)\d{4}))|"
    r"\b(?:up|down|near(?:s|ed|ing)?|reach(?:es|ed|ing)?|cross(?:es|ed|ing)?|pass(?:es|ed)?|eye(?:s|d|ing)?|test(?:s|ed|ing)?|touch(?:es|ed|ing)?|trad(?:es?|ed|ing) (?:at|around|near))\b(?=(?: by)? ?\$?\d)|"
    r"\b(?:قیمت|رشد|جهش|افزایش|کاهش|سقوط|ریزش|صعود|نزول|گران|ارزان)|\b(?:افت|رسید|ریخت|می ?ریز(?:د|ند)|رکورد زد|سقف (?:زد|تازه|جدید|تاریخی)|بالا (?:رفت|رفته|می ?(?:رود|روند))|پایین (?:آمد|آمده|رفت|رفته|می ?(?:آید|آیند|رود|روند)))\b", re.IGNORECASE)
AMOUNT = re.compile(r"[$€£] ?\d|\d ?k\b|\d ?(?:(?:[kmb]|thousand|million|billion|هزار|میلیون|میلیارد) ?)?(?:%|٪|\$|€|percent\b|per cent\b|dollars?\b|euros?\b|usd[tc]?\b|درصد|دلار|تومان|یورو)", re.IGNORECASE)


def names_coin(title: str) -> bool:
    return bool(COIN.search(title.translate(gheymat_news.PERSIAN_FIX)))


def price_title(title: str) -> bool:
    flat = title.translate(gheymat_news.PERSIAN_FIX)
    return bool(names_coin(title) and (MOVE.search(flat) or AMOUNT.search(flat)))


def without_copies(items: list[dict]) -> list[dict]:
    kept: list[dict] = []
    for item in sorted(items, key=lambda i: i["published"], reverse=True):
        same = next((n for n, other in enumerate(kept) if gheymat_news.near_identical(item["tokens"], other["tokens"])), None)
        if same is None and len(kept) < AGREEMENT["max_headlines"]:
            kept.append(item)
        elif same is not None and kept[same]["stateMedia"] and not item["stateMedia"]:
            kept[same] = item
    return sorted(kept, key=lambda i: i["published"], reverse=True)


def calendar(now: float) -> list[list]:
    first, last = (datetime.fromtimestamp(now + days * DAY, UTC).date().isoformat()
                   for days in (-AGREEMENT["calendar_back_days"], AGREEMENT["calendar_ahead_days"]))
    events = json.loads(EVENTS_FILE.read_text(encoding="utf-8"))["events"]
    near = sorted((e["date"], e["title"]["en"]) for e in events if first <= e["date"] <= last)
    return [[f"e{n}", day, title] for n, (day, title) in enumerate(near, 1)]


def headline(number: int, item: dict, now: float) -> dict:
    at = item["published"].timestamp()
    return {"id": f"h{number}", "age": round((now - at) / HOUR), "text": item["title"], "outlet": item["source"],
            "url": item["url"], "at": int(at), "state_media": item["stateMedia"]}


def fair_share(source: dict, items: list[dict]) -> list[dict]:
    kept = [i for i in items if not price_title(i["title"]) and (not source["keywords_only"] or names_coin(i["title"]))]
    return sorted(kept, key=lambda i: i["published"], reverse=True)[:source["max_items"]]


def gather(env, make_http, now: float) -> dict:
    sources, _ = gheymat_news.parse_sources({"GHEYMAT_AI_SOURCES": env.get(SOURCES_ENV)})
    found = gheymat_news.fetch_all(make_http, sources, datetime.fromtimestamp(now, UTC), time.monotonic)
    answers = [(source, got) for source, (got, _) in zip(sources, found) if got is not None]
    since = now - AGREEMENT["headline_hours"] * HOUR
    recent = [(source, [item for item in got if since <= item["published"].timestamp() <= now]) for source, got in answers]
    items = [item for _, got in recent for item in got]
    newest = max((item["published"].timestamp() for item in items), default=0)
    usable = [item for source, got in recent for item in fair_share(source, got)]
    return {"no_data": now - newest > AGREEMENT["newest_headline_hours"] * HOUR,
            "headlines": [headline(n, item, now) for n, item in enumerate(without_copies(usable), 1)],
            "calendar": calendar(now), "dropped_price_titles": sum(price_title(item["title"]) for item in items), "sources_answered": len(answers)}
