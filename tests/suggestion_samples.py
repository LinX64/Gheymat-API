import base64
import copy
import io
import json
import math
import random
import zipfile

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
ENV = {"GHEYMAT_STATE_KEY": base64.b64encode(b"s" * 32).decode(), "ANTHROPIC_API_KEY": "key"}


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


def reason(against=False, **changes):
    return {"kind": "trend", "against": against, "level": None, "short": both("Trend"), "title": both("The trend is clear"),
            "detail": both("The averages agree with each other"), **changes}


def reply_for(facts, side="buy", **changes):
    price, size, sign = facts["price"], facts["atr_day"], 1 if side == "buy" else -1
    edges = sorted((price - sign * 0.1 * size, price - sign * 0.3 * size))
    near = {"direction": side, "confidence": "medium", "entry_low": edges[0], "entry_high": edges[1],
            "targets": [price + sign * 3 * size, price + sign * 4 * size], "invalidation": price - sign * 1.3 * size,
            "valid_hours": 72, "reasons": [reason(), reason(against=True)], "change": both("A close below the zone"),
            "watch": both("Watch the next daily close"), "buy_above": None, "sell_below": None}
    rounded = {k: round(v, facts["decimals"]) if isinstance(v, float) else v for k, v in near.items()}
    rounded["targets"] = [round(t, facts["decimals"]) for t in near["targets"]]
    return copy.deepcopy(rounded | changes)


def none_reply(**changes):
    empty = dict.fromkeys(("entry_low", "entry_high", "invalidation", "valid_hours", "buy_above", "sell_below"))
    return {"direction": "none", "confidence": "low", **empty, "targets": [], "reasons": [reason(against=True)],
            "change": both("A clear break of the range"), "watch": both("Watch the next daily close"), **changes}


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


def prepared(market="btc", now=NOW, **kwargs):
    found = found_at(now, **kwargs)
    facts = suggestion_facts.build(found)
    return found, facts, suggestion_ask.input_for(market, found, facts, [], now)


class Model:
    def __init__(self, replies):
        self.replies, self.asked = replies, []

    def post(self, url, **kwargs):
        name = json.loads(kwargs["json"]["messages"][0]["content"])["market"]
        market = next(code for code, shown in NAMES.items() if shown == name)
        self.asked.append(market)
        reply = self.replies.get(market, none_reply())
        if isinstance(reply, Exception):
            raise reply
        return Answer(message(reply))


def ticking(now):
    times = iter([now, now, now + 90])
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


def two_day_records():
    patch = pytest.MonkeyPatch()
    patch.setattr(sf, "CHECK_DAYS", 20)
    facts = {m: sf.build(found_at(seed=ord(m[0]))) for m in sm.SOURCES}
    btc, eth, sol = (reply_for(facts[m]) for m in ("btc", "eth", "sol"))
    btc["reasons"][0]["level"] = facts["btc"]["levels"]["support"][0]["price"]
    ends = {"btc": btc["entry_low"], "eth": eth["invalidation"] * 0.99, "sol": sol["targets"][0] * 1.01}

    def source(session, code, moment):
        found = found_at(NOW, seed=ord(code[0]))
        if moment > NOW:
            entry = {"btc": btc, "eth": eth, "sol": sol}.get(code, {}).get("entry_high", facts[code]["price"])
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
    price = facts["xrp"]["price"]
    watch = none_reply(buy_above=price + facts["xrp"]["atr_day"], reasons=[reason(against=True)])
    for i, replies in enumerate(({"btc": btc, "eth": eth, "sol": sol, "xrp": watch}, {"xrp": watch})):
        body = sr.build(ENV, Model(replies), records, [], iter([NOW + i * DAY, NOW + i * DAY + 90]).__next__, NOW + i * DAY)
        records.append(json.loads(json.dumps(body)))
    patch.undo()
    return records
