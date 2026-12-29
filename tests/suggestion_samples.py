import base64
import copy
import io
import json
import math
import random
import zipfile
from datetime import UTC, datetime
from email.utils import format_datetime
from itertools import chain, repeat

import pytest

import suggestion_ask
import suggestion_facts
import suggestion_facts as sf
import suggestion_history as sh
import suggestion_market as sm
import suggestion_record as sr
from suggestion_market import NAMES
from suggestion_score import DAY, HOUR, whole_hour

NOW = 1_800_000_900
LATER = NOW + DAY + 200
SOURCES = [{"name": "Outlet One", "url": "https://one.example/rss", "lang": "en"},
           {"name": "Outlet Two", "url": "https://two.example/rss", "lang": "en"},
           {"name": "State Outlet", "url": "https://state.example/rss", "lang": "en", "state_media": True}]
ENV = {"GHEYMAT_STATE_KEY": base64.b64encode(b"s" * 32).decode(), "ANTHROPIC_API_KEY": "key",
       "SUGGESTION_NEWS_SOURCES": json.dumps(SOURCES)}
FEEDS = {"one.example": [(1, "Regulator approves new custody rules for banks"), (3, "Court ruling expected on exchange filing")],
         "two.example": [(2, "Large fund adds digital assets to its mandate"), (4, "Network upgrade goes live without trouble")]}


def series(count, step, end, price=100.0, moves=0.01, seed=4):
    rng, out = random.Random(seed), {}
    for i in range(count):
        close = price * math.exp(rng.gauss(0, moves))
        out[end - (count - i) * step] = (price, max(price, close) * 1.002, min(price, close) * 0.998, close, rng.uniform(5, 50))
        price = close
    return out


def found_at(now=NOW, price=100.0, seed=4):
    hours = series(719, HOUR, whole_hour(now), price, 0.004, seed)
    last = hours[max(hours)][3]
    days = series(719, DAY, int(now // DAY * DAY), price, 0.02, seed)
    scale = last / days[max(days)][3]
    days = {t: (*(v * scale for v in c[:4]), c[4]) for t, c in days.items()}
    return {"hours": hours, "days": days, "second": {t: c for t, c in hours.items() if t >= now - 2 * DAY}}


def both(en, fa="روند هنوز روشن نیست"):
    return {"en": en, "fa": fa}


def reason(against=False, ids=("1h.ema20",), **changes):
    return {"inputs": list(ids), "against": against, "text": both("Price is above its 20-day average"), **changes}


def view(direction="up", strength="clear", ids=("1h.ema20",), **changes):
    reasons = [] if direction == "nothing" else [reason(ids=ids), reason(against=True, ids=ids[:1])]
    return copy.deepcopy({"direction": direction, "strength": strength, "line": both("The view for five days"),
                          "reasons": reasons, "change": both("A close below the zone"), **changes})


def news_view(direction="up", strength="clear", ids=("h1", "h2"), **changes):
    return view(direction, strength, ids, **changes)


def agree(*codes, direction="up"):
    return {"chart": {code: view(direction) for code in codes}, "news": {code: news_view(direction) for code in codes}}


def message(reply, **changes):
    return {"model": suggestion_ask.MODEL, "stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(reply)}],
            "usage": {"input_tokens": 9000, "output_tokens": 5000}, **changes}


class Answer:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class Feed:
    status_code = 200

    def __init__(self, items, host, now):
        rows = "".join(f"<item><title>{title}</title><link>https://{host}/{age}-{n}</link>"
                       f"<pubDate>{format_datetime(datetime.fromtimestamp(now - age * HOUR, UTC))}</pubDate></item>"
                       for n, (age, title) in enumerate(items))
        self.body = f"<rss><channel>{rows}</channel></rss>".encode()

    def iter_content(self, chunk_size):
        yield self.body


def prepared(market="btc", now=NOW, **kwargs):
    found = found_at(now, **kwargs)
    facts = suggestion_facts.build(found)
    return found, facts, suggestion_ask.chart_input(market, found, facts, now)


class Model:
    def __init__(self, chart=None, news=None, feeds=None):
        self.chart, self.news = chart or {}, {} if news is None else news
        self.feeds, self.now, self.asked, self.bodies = FEEDS if feeds is None else feeds, NOW, [], {}

    def get(self, url, **kwargs):
        host = url.split("/")[2]
        return Feed(self.feeds.get(host, []), host, self.now)

    def post(self, url, **kwargs):
        sent = json.loads(kwargs["json"]["messages"][0]["content"])
        name = next((code for code, shown in NAMES.items() if shown == sent.get("coin")), "news")
        self.asked.append(name)
        self.bodies[name] = sent
        if name == "news":
            reply = self.news if isinstance(self.news, Exception) else {
                code: self.news.get(code, view("nothing", "weak")) for code in sent["coins"]}
        else:
            reply = self.chart.get(name, view("nothing", "weak"))
            reply = reply.pop(0) if isinstance(reply, list) else reply
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, Answer) else Answer(message(reply))


def ticking(now):
    times = chain([now, now], repeat(now + 90))
    return lambda: next(times)


OWN = {"head_repository_id": 1, "repository_id": 1, "head_branch": "master"}


def packed(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name if "." in name else f"{name}.bin", raw)
    return buffer.getvalue()


class Response:
    def __init__(self, content=b"", items=()):
        self.content, self.items = content, items

    def json(self):
        return {"artifacts": list(self.items)}


class Hub:
    def __init__(self):
        self.items, self.copies = {sh.ARTIFACT: [], sh.CLAIM: []}, {}

    def add(self, name, moment, files=None, expired=False, **run):
        ident = f"https://{len(self.copies)}"
        self.copies[ident] = packed(files or {})
        self.items[name].append({"id": ident, "expired": expired, "created_at": sh.stamp(moment), "workflow_run": {**OWN, **run},
                                 "archive_download_url": ident})

    def get(self, path, name=None, per_page=100, page=1):
        return Response(items=self.items[name][::-1][per_page * (page - 1):per_page * page]) if name else Response(self.copies[path])


def made_hours(start, prices):
    return {whole_hour(start) + i * HOUR: (p, p * 1.0001, p * 0.9999, p, 1.0) for i, p in enumerate(prices)}


def two_day_records(replies=None):
    patch = pytest.MonkeyPatch()
    patch.setattr(sf, "CHECK_DAYS", 20)
    facts = {m: sf.build(found_at(seed=ord(m[0]))) for m in sm.SOURCES}
    ideas = {m: sh.levels(m, "buy", facts[m]["price"], facts[m]["atr_day"], NOW) for m in ("btc", "eth", "sol")}
    ends = {"btc": ideas["btc"]["entry_low"], "eth": ideas["eth"]["stop"] * 0.99, "sol": ideas["sol"]["targets"][0] * 1.01}

    def source(session, code, moment):
        found = found_at(NOW, seed=ord(code[0]))
        if moment > NOW:
            entry = ideas[code]["entry_high"] if code in ideas else facts[code]["price"]
            end = ends.get(code, facts[code]["price"])
            found["hours"] |= made_hours(NOW, [facts[code]["price"], *[entry] * 4, *[end] * 19])
            found["days"] = found_at(moment, seed=ord(code[0]))["days"]
            found["second"] = found["hours"]
        return found

    patch.setattr(sm, "SOURCES", dict.fromkeys(sm.SOURCES, source))
    news = [{"id": "n", "seen": facts["btc"]["biggest_move"]["from"], "category": "crypto", "text": "Short text",
             "en": "Short text", "fa": "متن کوتاه"}]
    patch.setattr(sr, "news_rows", lambda env: news)
    records = []
    for i, model in enumerate(Model(**reply) for reply in replies or (agree("btc", "eth", "sol"), {})):
        model.now = NOW + i * DAY
        body = sr.build(ENV, model, records, [], iter([NOW + i * DAY, NOW + i * DAY + 90]).__next__, NOW + i * DAY)
        records.append(json.loads(json.dumps(body)))
    patch.undo()
    return records
