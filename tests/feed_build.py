import base64
import datetime as clock
import functools
import hashlib
import json
import math
import os
import random
import runpy
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"
START = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)


class Clock:
    now = START


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(Clock.now.timestamp(), tz)


def no_lookup(*args, **rest):
    raise OSError("not recorded")


if __name__ == "__main__":
    clock.datetime = Frozen
    time.time = lambda: Clock.now.timestamp()
    time.sleep = lambda seconds: None
    os.urandom = bytes
    socket.getaddrinfo = no_lookup
sys.path.insert(0, str(TOOLS))

import crypto_history
import endpoints
import gheymat_messages
import usd_ticker

INSTRUMENTS = json.loads((TOOLS / "instruments.json").read_text(encoding="utf-8"))
TEST_KEYS = [base64.b64encode(bytes(range(n, n + 32))).decode() for n in (0, 32, 64)]
SETTINGS = {"GHEYMAT_ORDER": "live-first", "GHEYMAT_PLAIN": "1", "GHEYMAT_PRICE_CHECK": "usd,gram", "ANTHROPIC_API_KEY": "test",
            "GHEYMAT_PAYLOAD_KEY": TEST_KEYS[0], "GHEYMAT_SIGNING_KEY": TEST_KEYS[1], "GHEYMAT_STATE_KEY": TEST_KEYS[2],
            "GHEYMAT_AI_SOURCES": json.dumps([{"name": "Wire", "url": "https://feed.example/rss", "category": "markets"}])}
MESSAGES = {"LIVE_NOTIFY_SECRET": "test", "TELEGRAM_BOT_TOKEN": "test"}
SLOW = ["--history", "--ai", "--backfill", "2"]
RUNS = [
    (0, 1.0, {"GHEYMAT_ORDER": "default"}, SLOW),
    (5, 1.002, {}, ["--ai", "--defer-news"]),
    (12, 1.4, {}, [*SLOW, "--defer-news"]),
    (20, 1.003, {"GHEYMAT_ORDER": "primary-only"}, []),
    (25, 1.003, {}, ["--news-only"]),
    (26, 1.003, MESSAGES, ["--notify"]),
    (30, 1.004, {}, ["--mark"]),
    (40, None, {}, []),
    (42, 1.004, {}, ["--history"]),
    (500, 1.01, {"GHEYMAT_PLAIN": "0"}, SLOW),
    (505, 1.01, {"GHEYMAT_PLAIN": "0", "GHEYMAT_PAYLOAD_KEY": "", "GHEYMAT_SIGNING_KEY": ""}, SLOW),
]
SENT = []


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def level(ins):
    return 20000 + 700 * INSTRUMENTS.index(ins)


def live_page(scale):
    page = {"last_modified": "December 7, 2026 12:20"}
    for ins in INSTRUMENTS:
        key = ins.get("bonbast_key")
        if not key or ins.get("computed"):
            continue
        sell = str(round(level(ins) * scale))
        if ins["kind"] == "currency":
            page |= {f"{key}1": sell, f"{key}2": str(round(level(ins) * scale * 0.99))}
        elif ins["kind"] == "coin":
            page |= {key: sell, f"{key}2": str(round(level(ins) * scale * 0.98))}
        else:
            page[key] = sell
    return page


def primary_page():
    at = stamp(Clock.now - timedelta(minutes=2))
    return [{"ab": ins["code"], "ps": [{"bp": level(ins) * 0.991 / ins["unit"], "sp": level(ins) * 1.001 / ins["unit"], "ts": at}]}
            for ins in INSTRUMENTS if not ins.get("computed")]


def converter():
    return {ins["code"].upper(): 1 + INSTRUMENTS.index(ins) / 10 for ins in INSTRUMENTS if ins["kind"] == "currency"} | {"EUR": 1}


def tickers(code):
    return 0.05 * 1.7 ** (list(usd_ticker.PAIRS).index(code) % 25)


def candles(pair, interval):
    code = next(c for c, name in crypto_history.PAIRS.items() if name == pair)
    wave = random.Random(pair)
    count, step = (400, 86400) if interval == 1440 else (300, 7 * 86400)
    first = int(START.timestamp()) // 86400 * 86400 - (count - 1) * step
    rows = [[first + n * step, 0, 0, 0, str(tickers(code) * math.exp(wave.gauss(0, 0.02)))] for n in range(count)]
    return {"error": [], "result": {pair: rows, "last": 0}}


def series(name):
    wave, value, rows = random.Random(name), 80.0, ["DATE,VALUE"]
    for n in range(1500, 3, -1):
        value *= math.exp(wave.gauss(0, 0.015))
        rows.append(f"{(START - timedelta(days=n)).date()},{value:.2f}")
    return "\n".join(rows)


def spot():
    codes = [c for c in usd_ticker.PAIRS if c != "usdt"]
    return ([{"symbol": f"{c.upper()}-USDT", "high": tickers(c) * 1.1, "low": tickers(c) * 0.9, "volValue": 5e6,
              "changeRate": "0.0123", "last": str(tickers(c))} for c in codes],
            [{"currency_pair": f"{c.upper()}_USDT", "high_24h": tickers(c) * 1.1, "low_24h": tickers(c) * 0.9, "quote_volume": 4e6,
              "change_percentage": "1.25", "last": str(tickers(c))} for c in codes])


def feed():
    titles = ["Gold prices climb as dollar slips", "Iran rial weakens against dollar", "Oil markets steady before meeting"]
    items = "".join(f"<item><title>{title}</title><link>https://feed.example/{n}-{Clock.now.hour}</link>"
                    f"<pubDate>{format_datetime(Clock.now - timedelta(minutes=30 + n))}</pubDate>"
                    f"<description>{title}</description></item>" for n, title in enumerate(titles))
    return f"<?xml version='1.0'?><rss version='2.0'><channel><title>t</title>{items}</channel></rss>"


def archive(date):
    return (HERE / "fixtures" / "archive-2020-03-20.html").read_text(encoding="utf-8").replace("2020-03-20", date)


def metal(url):
    prices = {"XAG": 58.2, "XPT": 1650.0, "XPD": 1480.0, "HG": 5.4, "XAU": 4200.0}
    symbol = url.rsplit("/", 1)[1]
    return {"symbol": symbol, "currency": "USD", "price": prices[symbol], "updatedAt": stamp(Clock.now)}


def summary():
    text = {"en": "Gold prices rose as the dollar slipped", "fa": "قیمت طلا بالا رفت", "effect": "gold_up", "confidence": "high"}
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(text)}],
            "usage": {"input_tokens": 300, "output_tokens": 60}}


def dollar_depth():
    price = level(INSTRUMENTS[0])
    return {"bids": [[str(price * 0.999), "1"]], "asks": [[str(price), "1"]]}


EXACT = {
    f"{endpoints.RATES_PRIMARY}/archive": lambda ask: archive(ask["data"]["date"]),
    f"{endpoints.RATES_PRIMARY}/json": lambda ask: live_page(ask["scale"]),
    f"{endpoints.RATES_PRIMARY}/converter": lambda ask: converter(),
    f"{endpoints.RATES_SECOND}/latest": lambda ask: primary_page(),
    endpoints.TICKER_FIRST: lambda ask: {"error": [], "result": {a: {"c": [str(tickers(c))]} for c, (_, a) in usd_ticker.PAIRS.items()}},
    endpoints.TICKER_SECOND: lambda ask: {"code": "200000", "data": {"ticker": spot()[0]}},
    endpoints.TICKER_THIRD: lambda ask: spot()[1],
    endpoints.CANDLES_FIRST: lambda ask: candles(ask["params"]["pair"], ask["params"]["interval"]),
    endpoints.CANDLES_DEEP: lambda ask: {"code": "200000", "data": []},
    endpoints.POUND_RATE: lambda ask: [{"date": "2026-12-06", "base": "EUR", "quote": "SYP", "rate": 130.5}],
    endpoints.CHECK_USD: lambda ask: dollar_depth(),
    endpoints.AI_MESSAGES: lambda ask: summary(),
    "https://feed.example/rss": lambda ask: feed(),
}
STARTS = {
    endpoints.RATES_PRIMARY: lambda ask: 'var param = "abc";',
    endpoints.MACRO_SERIES.split("{")[0]: lambda ask: series(ask["url"]),
    endpoints.METAL_PRICE.split("{")[0]: lambda ask: metal(ask["url"]),
    endpoints.LIVE_NOTIFY: lambda ask: {"ok": True},
}


def reply(url, params, data, scale):
    if scale is None and url.startswith(endpoints.RATES_PRIMARY):
        return None
    found = EXACT.get(url) or next((make for start, make in STARTS.items() if url.startswith(start)), None)
    if found is None:
        raise requests.ConnectionError("not recorded")
    return found({"url": url, "params": params, "data": data, "scale": scale})


def answer(scale):
    def request(self, method, url, params=None, data=None, **rest):
        if rest.get("json") is not None:
            SENT.append([url, rest["json"]])
        body = reply(url, params, data, scale)
        response = requests.Response()
        response.status_code = 200 if body is not None else 403
        response.encoding = "utf-8"
        response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
        response._content_consumed = True
        return response
    return request


class Accepted:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return None

    def read(self):
        return b'{"ok": true, "result": {"message_id": 1}}'


def message(request, timeout=None):
    SENT.append([request.full_url, (request.data or b"").decode()])
    return Accepted()


def seed(out):
    codes = {}
    for ins in [i for i in INSTRUMENTS if i["code"] in ("usd", "eur", "gbp", "aed", "cad", "try", "chf", "azadi")]:
        wave, price, days = random.Random(ins["code"]), float(level(ins)), {}
        for n in range(1, 1700):
            day = (START - timedelta(days=n)).date()
            if day.weekday() != 4 and n not in (3, 900):
                days[day.isoformat()] = [round(price * 0.99), round(price)]
                price *= math.exp(wave.gauss(0, 0.008))
        codes[ins["code"]] = days
    (out / "v1").mkdir(parents=True)
    (out / "v1" / "daily.json").write_text(json.dumps({"start": "2012-10-09", "codes": codes}), encoding="utf-8")


def digests(folder):
    groups = {}
    for file in sorted(f for name in ("out", "state") for f in (folder / name).rglob("*") if f.is_file()):
        where = file.relative_to(folder)
        groups.setdefault(where.parent.as_posix(), []).append(f"{where.name} {hashlib.sha256(file.read_bytes()).hexdigest()}")
    return groups


def one(folder, number):
    minutes, scale, settings, args = RUNS[number]
    Clock.now = START + timedelta(minutes=minutes)
    requests.Session.request = answer(scale)
    urllib.request.urlopen = message
    gheymat_messages.publish = functools.partial(gheymat_messages.publish, path=folder / "messages.json")
    state = folder / "state"
    os.environ.update({**SETTINGS, "GHEYMAT_STATE_DIR": str(state), "GHEYMAT_LIVE_STATE": str(state / "live.json"), **settings})
    random.seed(number)
    sys.argv = ["gheymat_snapshot.py", "--out", str(folder / "out"), *args]
    try:
        runpy.run_path(str(TOOLS / "gheymat_snapshot.py"), run_name="__main__")
    finally:
        (folder / "state" / "sent.json").write_text(json.dumps(sorted(map(json.dumps, SENT))), encoding="utf-8")


def build(folder):
    (folder / "state").mkdir(parents=True)
    seed(folder / "out")
    (folder / "messages.json").write_text('{"messages":[]}', encoding="utf-8")
    results = []
    for number in range(len(RUNS)):
        done = subprocess.run([sys.executable, __file__, str(folder), str(number)], capture_output=True, text=True)
        results.append({"exit": done.returncode, "out": done.stdout.splitlines(), "err": done.stderr.splitlines(),
                        "files": digests(folder)})
    return results


if __name__ == "__main__":
    one(Path(sys.argv[1]), int(sys.argv[2]))
