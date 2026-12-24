import base64
import datetime as clock
import hashlib
import json
import math
import os
import random
import runpy
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

TOOLS = Path(__file__).resolve().parent.parent / "tools"
START = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)


class Clock:
    now = START


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(Clock.now.timestamp(), tz)


clock.datetime = Frozen
time.time = lambda: Clock.now.timestamp()
time.sleep = lambda seconds: None
sys.path.insert(0, str(TOOLS))

import crypto_history
import endpoints
import usd_ticker

INSTRUMENTS = json.loads((TOOLS / "instruments.json").read_text(encoding="utf-8"))
SEALING = {"GHEYMAT_PAYLOAD_KEY": base64.b64encode(bytes(range(32))).decode(),
           "GHEYMAT_SIGNING_KEY": base64.b64encode(bytes(range(32, 64))).decode()}
RUNS = [
    (0, 1.0, {}, ["--history", "--ai", "--backfill", "2"]),
    (5, 1.002, {"GHEYMAT_ORDER": "live-first"}, ["--ai", "--defer-news"]),
    (12, 1.4, {"GHEYMAT_ORDER": "live-first"}, ["--history", "--ai"]),
    (20, 1.003, {"GHEYMAT_ORDER": "primary-only"}, []),
]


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


def reply(method, url, params, scale):
    if url == f"{endpoints.RATES_PRIMARY}/json":
        return live_page(scale)
    if url == f"{endpoints.RATES_PRIMARY}/converter":
        return converter()
    if url.startswith(endpoints.RATES_PRIMARY) and method == "GET":
        return 'var param = "abc";'
    if url == f"{endpoints.RATES_SECOND}/latest":
        return primary_page()
    if url == endpoints.TICKER_FIRST:
        return {"error": [], "result": {alias: {"c": [str(tickers(c))]} for c, (_, alias) in usd_ticker.PAIRS.items()}}
    if url == endpoints.TICKER_SECOND:
        return {"code": "200000", "data": {"ticker": spot()[0]}}
    if url == endpoints.TICKER_THIRD:
        return spot()[1]
    if url == endpoints.CANDLES_FIRST:
        return candles(params["pair"], params["interval"])
    if url == endpoints.CANDLES_DEEP:
        return {"code": "200000", "data": []}
    if url == endpoints.POUND_RATE:
        return [{"date": "2026-12-06", "base": "EUR", "quote": "SYP", "rate": 130.5}]
    if url.startswith(endpoints.MACRO_SERIES.split("{")[0]):
        return series(url)
    raise requests.ConnectionError("not recorded")


def answer(scale):
    def request(self, method, url, params=None, **rest):
        body = reply(method.upper(), url, params, scale)
        response = requests.Response()
        response.status_code = 200
        response.encoding = "utf-8"
        response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
        return response
    return request


def seed(out):
    codes = {}
    for ins in [i for i in INSTRUMENTS if i["code"] in ("usd", "eur", "azadi")]:
        wave, price, days = random.Random(ins["code"]), float(level(ins)), {}
        for n in range(1, 1700):
            day = (START - timedelta(days=n)).date()
            if day.weekday() != 4 and n not in (3, 900):
                days[day.isoformat()] = [round(price * 0.99), round(price)]
                price *= math.exp(wave.gauss(0, 0.008))
        codes[ins["code"]] = days
    (out / "v1").mkdir(parents=True)
    (out / "v1" / "daily.json").write_text(json.dumps({"start": "2012-10-09", "codes": codes}), encoding="utf-8")


def digests(out):
    return {file.relative_to(out).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in sorted(out.rglob("*")) if file.is_file() and file.relative_to(out).parts[0] != "d"}


def build(folder):
    out, state = folder / "out", folder / "state"
    state.mkdir(parents=True)
    seed(out)
    results, before = [], {}
    for number, (minutes, scale, settings, args) in enumerate(RUNS):
        Clock.now = START + timedelta(minutes=minutes)
        requests.Session.request = answer(scale)
        os.environ.update({"GHEYMAT_ORDER": "default", **SEALING, "GHEYMAT_PLAIN": "1", "GHEYMAT_STATE_DIR": str(state),
                           "GHEYMAT_LIVE_STATE": str(state / "live.json"), **settings})
        random.seed(number)
        sys.argv = ["gheymat_snapshot.py", "--out", str(out), *args]
        try:
            runpy.run_path(str(TOOLS / "gheymat_snapshot.py"), run_name="__main__")
        except SystemExit as done:
            after = digests(out)
            results.append({"exit": done.code, "files": len(after),
                            "changed": {name: digest for name, digest in after.items() if before.get(name) != digest}})
            before = after
    (folder / "result.json").write_text(json.dumps(results), encoding="utf-8")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
