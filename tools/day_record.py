#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import sys
import zipfile
import zlib
from bisect import bisect_left, bisect_right
from datetime import date, datetime, time, timedelta, timezone
from operator import itemgetter
from pathlib import Path
from time import sleep as pause
from zoneinfo import ZoneInfo

import requests

import feed_sources
import gheymat_ai
import gheymat_forecast as fc
import gheymat_reader
import gheymat_seal
import headline_log
from times import parsed

TEHRAN = ZoneInfo("Asia/Tehran")
DAY = timedelta(days=1)
FIRST_DAY = date(2026, 12, 23)
TETHER = "usdt"
CURRENCIES = ("usd", TETHER)
METALS = (*fc.COINS, "gram")
CODES = (*CURRENCIES, *METALS)
METAL_CLOSE, OPENING = time(20, 45), time(8, 0)
COMPLETE, METAL_COMPLETE = time(23, 0), time(20, 0)
LAST_TRY = time(5, 0)
WRONG_UNIT = math.log(2)
MAX_REPEATS = 1 - fc.BAND
HEADLINE_FIELDS = ("id", "first_seen", "category", "model_effect", "model_confidence")
PUBLISHED_FIELDS = ("method", "basis", "target", "generatedAt", "low", "likely", "high")
REQUIRED = frozenset({"day", "made", "history", "forecasts"})
INFO = b"day-record"
ARTIFACT = "day-record"
MEMBER = re.compile(r"(\d{4}-\d{2}-\d{2})\.bin")
API = "https://api.github.com/repos/"
TRIES = 3
KEEP_COPIES = 3
DIST, STATE, OUT = Path("dist"), Path(".feed-state"), Path(".day-out")


class NotReady(Exception):
    pass


class GitHub:
    def __init__(self, env, http=requests):
        self.base, self.token, self.http = f"{API}{env['GITHUB_REPOSITORY']}", env["GH_TOKEN"], http

    def get(self, path: str, **params):
        url = path if path.startswith("https://") else self.base + path
        resp = self.http.get(url, params=params, timeout=(5, 30),
                             headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json"})
        resp.raise_for_status()
        return resp


def local(stamp: str) -> datetime:
    return parsed(stamp).astimezone(TEHRAN)


def next_opening(day: date) -> datetime:
    after = day + DAY
    while after.weekday() == fc.FRIDAY:
        after += DAY
    return datetime.combine(after, OPENING, TEHRAN)


def day_points(doc: dict, day: date) -> list[dict]:
    return [p for p in doc.get("points", []) if local(p["ts"]).date() == day]


def own_closes(doc: dict, code: str, until: date) -> dict:
    out: dict = {}
    for point in sorted(doc.get("points", []), key=itemgetter("ts")):
        price = next((point[k] for k in ("sell", "buy", "price") if point.get(k)), None)
        moment = local(point["ts"])
        late = code in METALS and moment.time() > METAL_CLOSE
        if price and not late and moment.date() <= until:
            out[moment.date()] = (float(price), point["ts"])
    return out


def used_history(code: str, daily: dict, doc: dict, day: date) -> dict:
    series = daily["codes"].get(code, {})
    kept = {d: p for d, p in fc.clean_series(gheymat_ai.points_from_series(series)) if d <= day}
    end = max(kept, default=date.min)
    kept |= {d: price for d, (price, _) in own_closes(doc, code, day).items() if d > end}
    return {d.isoformat(): p for d, p in sorted(kept.items())}


def open_days(closes: dict) -> list[date]:
    coins, out, last = [closes[c] for c in fc.COINS if c in closes], [], {}
    for day in sorted({d for prices in coins for d in prices}):
        now = {i: prices[day] for i, prices in enumerate(coins) if day in prices}
        if day.weekday() != fc.FRIDAY and any(last.get(i) != price for i, price in now.items()):
            out.append(day)
        last |= now
    return out


def same_unit(points: list[tuple[date, float]]) -> tuple[list[tuple[date, float]], set[date]]:
    out, breaks, factor, last = [], set(), 1.0, None
    for day, price in points:
        if last is not None and abs(math.log(price / last)) > WRONG_UNIT:
            factor *= last / price
            breaks.add(day)
        out.append((day, price * factor))
        last = price
    return out, breaks


def next_day_returns(series: fc.Series, days: list[date], breaks: set[date]) -> list[tuple]:
    after = dict(zip(days, days[1:]))
    return [(a, b, math.log(q / p), s)
            for a, b, p, q, s in zip(series.dates, series.dates[1:], series.prices, series.prices[1:], series.sigma)
            if after[a] == b and b not in breaks]


def window_of(returns: list[tuple], day: date) -> list[tuple]:
    first = bisect_left(returns, day - timedelta(days=fc.LOOKBACK_DAYS), key=itemgetter(0))
    return returns[first:bisect_right(returns, day, key=itemgetter(1))]


def bands_at(series: fc.Series, returns: list[tuple], day: date) -> dict | None:
    window = window_of(returns, day)
    sigma = series.sigma_at(day)
    follows = fc.band_at(window, day, sigma, fc.DEFAULT_METHOD)
    if follows is None or sum(r == 0 for _, _, r, _ in window) >= MAX_REPEATS * len(window):
        return None
    fixed = fc.quantile(sorted(abs(r) for _, _, r, _ in window), fc.BAND)
    even = fc.quantile(sorted(abs(r) / s for _, _, r, s in window), fc.BAND) * sigma
    return {"follows": [follows[0], follows[2]], "fixed": [-fixed, fixed], "even": [-even, even]}


def ranges(history: dict) -> dict:
    closes = {code: {date.fromisoformat(d): p for d, p in series.items()} for code, series in history.items()}
    days, out = open_days(closes), {}
    for code, prices in sorted(closes.items()):
        points, breaks = same_unit([(d, prices[d]) for d in days if d in prices])
        if not points or points[-1][0] != days[-1]:
            continue
        series = fc.Series(points)
        bands = bands_at(series, next_day_returns(series, days, breaks), days[-1])
        if bands is not None:
            out[code] = {"basisDay": days[-1].isoformat(), "basis": prices[days[-1]], "bands": bands,
                         "state": series.regime_of(days[-1]), "still": len({p for _, p in points[-3:]}) == 1}
    return out


def replay(records: list[dict]) -> dict:
    out: dict = {}
    for record in sorted(records, key=itemgetter("day")):
        for code, changes in record["history"].items():
            series = out.setdefault(code, {})
            series |= changes
            out[code] = {d: p for d, p in series.items() if p is not None}
    return out


def changed(known: dict, current: dict) -> dict:
    return {d: current.get(d) for d in sorted({*known, *current}) if known.get(d) != current.get(d)}


def outcome(records: list[dict], day: date, history: dict) -> dict | None:
    before = [r for r in records if r["day"] < day.isoformat()]
    if not before:
        return None
    last, today, codes = max(before, key=itemgetter("day")), day.isoformat(), {}
    if last["forecasts"]["target"] == today:
        for code, made in last["forecasts"]["codes"].items():
            close = history.get(code, {}).get(today)
            if close:
                codes[code] = {"close": close, "moved": math.log(close / made["basis"])}
    return {"of": last["day"], "codes": codes}


def saved(logical: str) -> dict | None:
    return gheymat_seal.load_published(DIST, logical, gheymat_reader.Reader.from_env())


def saved_inputs(day: date, problems: list[str]) -> tuple[dict, dict]:
    daily = saved("v1/daily.json")
    if not daily or not daily.get("codes"):
        raise NotReady("no saved history")
    found = {code: saved(f"v1/intraday/{code}") for code in CODES}
    docs = {code: doc or {} for code, doc in found.items()}
    if not any(day_points(doc, day) for doc in docs.values()):
        raise NotReady("no saved points for the day")
    last = {code: max((local(p["ts"]).time() for p in day_points(doc, day)), default=time.min)
            for code, doc in docs.items()}
    if max(last.values()) < COMPLETE:
        problems.append(f"saved points stop at {max(last.values()):%H:%M}")
    early = [code for code in CODES if last[code] < (METAL_COMPLETE if code in METALS else COMPLETE)]
    problems += [f"intraday missing {code}" if found[code] is None else f"points stop early {code}" for code in early]
    return daily, docs


def published_forecasts(day: date, records: list[dict], problems: list[str], notes: list[str]) -> dict:
    seen = {code for record in records for code in record.get("published", {})}
    out = {}
    for code in CODES:
        doc = saved(f"v1/ai/forecast/{code}")
        if not doc:
            (problems if code in seen or code == "usd" else notes).append(f"forecast missing {code}")
            continue
        if local(doc["generatedAt"]).date() > day:
            problems.append(f"forecast after day {code}")
        out[code] = {k: doc.get(k) for k in PUBLISHED_FIELDS}
    return out


def headlines(env, day: date, problems: list[str]) -> list[dict]:
    try:
        if not headline_log.log_path(STATE).is_file():
            raise FileNotFoundError
        rows = headline_log.read_rows(STATE, headline_log.state_keys(env))
        return [{k: r.get(k) for k in HEADLINE_FIELDS} for r in rows if local(r["first_seen"]).date() == day]
    except Exception as e:
        problems.append(f"headlines {type(e).__name__}")
        return []


def hourly_points(fetch, day: date, problems: list[str]) -> dict[str, list[list]]:
    try:
        rows = [row for row in fetch(requests.Session()) if isinstance(row, dict) and row.get("ab") in CODES]
        points = {row["ab"]: sorted(([stamp, p.get("sp"), p.get("bp")] for p in row.get("ps") or []
                                     if (stamp := feed_sources.normalize_ts(p.get("ts")))), key=itemgetter(0))
                  for row in rows}
        if not all(any(local(p[0]).date() == day for p in points.get(code, [])) for code in CODES):
            problems.append("hourly missing")
        return points
    except Exception as e:
        problems.append(f"hourly {type(e).__name__}")
        return {}


def build(env, day: date, now: datetime, fetch, records: list[dict], problems: list[str]) -> dict:
    daily, docs = saved_inputs(day, problems)
    known = replay([r for r in records if r["day"] < day.isoformat()])
    no_history = [code for code in CODES if code not in daily["codes"]]
    history = {code: used_history(code, daily, docs[code], day) for code in CODES}
    history |= {code: {**known.get(code, {}), **history[code]} for code in no_history}
    closes = {code: own_closes(docs[code], code, day).get(day) for code in CODES}
    problems += [f"close before the evening {code}" for code in METALS
                 if not closes.get(code) or local(closes[code][1]).time() < METAL_COMPLETE]
    target = next_opening(day)
    hourly = hourly_points(fetch, day, problems)
    tether = hourly.get(TETHER, [])
    notes: list[str] = []
    return {
        "day": day.isoformat(),
        "made": now.isoformat(),
        "points": {code: day_points(docs[code], day) for code in CODES},
        "closes": {code: {"price": found[0], "ts": found[1]} for code, found in closes.items() if found},
        "hourly": [p for p in tether if local(p[0]).date() <= day],
        "hourlyAfter": [p for p in tether if local(p[0]).date() > day],
        "hourlyAll": hourly,
        "headlines": headlines(env, day, problems),
        "history": {code: changed(known.get(code, {}), history[code]) for code in CODES},
        "forecasts": {"target": target.date().isoformat(), "late": now >= target, "method": fc.METHODS[fc.DEFAULT_METHOD],
                      "codes": ranges(history)},
        "published": published_forecasts(day, records, problems, notes),
        "outcome": outcome(records, day, history),
        "noHistory": no_history,
        "missedDays": [],
        "problems": problems,
        "notes": notes,
    }


def sealed(body: dict, keys) -> bytes:
    return headline_log.seal(keys, zlib.compress(json.dumps(body, separators=(",", ":")).encode("utf-8")))


def opened(raw: bytes, keys, required=REQUIRED) -> dict:
    body = json.loads(zlib.decompress(headline_log.unseal(keys, raw)))
    if not required <= set(body):
        raise ValueError("record shape")
    return body


def downloaded(hub: GitHub, url: str) -> dict[str, bytes]:
    for attempt in range(TRIES):
        try:
            with zipfile.ZipFile(io.BytesIO(hub.get(url).content)) as archive:
                return {name: archive.read(name) for name in archive.namelist()}
        except (requests.RequestException, zipfile.BadZipFile):
            if attempt == TRIES - 1:
                raise
            pause(5)
    raise RuntimeError("unreachable")


def made_at(body: dict) -> datetime:
    return datetime.fromisoformat(body["made"])


def enough(copies: list[dict[str, bytes]]) -> bool:
    days = {match[1]: name for found in copies for name in found if (match := MEMBER.fullmatch(name))}
    return len(copies) >= KEEP_COPIES and bool(days) and not missed(days, date.fromisoformat(max(days)))


def stored_days(hub: GitHub, keys, artifact=ARTIFACT, required=REQUIRED) -> tuple[dict[str, bytes], list[dict], list[str]]:
    files: dict[str, bytes] = {}
    records: dict[str, dict] = {}
    problems: set[str] = set()
    items = hub.get("/actions/artifacts", name=artifact, per_page=100).json()["artifacts"]
    copies: list[dict[str, bytes]] = []
    for item in sorted(items, key=itemgetter("created_at"), reverse=True):
        if enough(copies):
            break
        run = item["workflow_run"]
        if item["expired"] or run["head_repository_id"] != run["repository_id"]:
            continue
        try:
            copies.append(downloaded(hub, item["archive_download_url"]))
        except Exception as e:
            problems.add(f"download {item['id']} {type(e).__name__}")
    for found in reversed(copies):
        for name, raw in found.items():
            match = MEMBER.fullmatch(name)
            if not match:
                continue
            files.setdefault(match[1], raw)
            try:
                body = opened(raw, keys, required)
            except Exception as e:
                problems.add(f"unreadable {match[1]} {type(e).__name__}")
                continue
            if match[1] not in records or made_at(body) < made_at(records[match[1]]):
                records[match[1]], files[match[1]] = body, raw
    return files, list(records.values()), sorted(problems)


def missed(files: dict, day: date) -> list[str]:
    expected = [(FIRST_DAY + DAY * n).isoformat() for n in range((day - FIRST_DAY).days)]
    return [d for d in expected if d not in files]


def keep(files: dict[str, bytes], folder: Path = OUT) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for day, raw in files.items():
        (folder / f"{day}.bin").write_bytes(raw)


def summary(body: dict) -> str:
    counts = {
        "points": sum(len(v) for v in body["points"].values()),
        "closes": len(body["closes"]),
        "hourly": len(body["hourly"]),
        "headlines": len(body["headlines"]),
        "history days": sum(len(v) for v in body["history"].values()),
        "forecast codes": len(body["forecasts"]["codes"]),
        "published forecasts": len(body["published"]),
        "codes without history": len(body["noHistory"]),
        "missed days": len(body["missedDays"]),
        "problems": len(body["problems"]),
        "notes": len(body["notes"]),
    }
    return ", ".join(f"{name} {count}" for name, count in counts.items())


def record(env, log, now: datetime, hub: GitHub, fetch) -> int:
    keys = headline_log.state_keys({headline_log.STATE_ENV: env.get(headline_log.STATE_ENV)}, INFO)
    if not keys:
        raise NotReady("no state key")
    day = now.astimezone(TEHRAN).date() - DAY
    files, records, problems = stored_days(hub, keys)
    gaps = missed(files, day)
    if problems or gaps:
        log(f"::warning::day record: earlier files with problems {len(problems)}, missed days {len(gaps)}")
    if day.isoformat() in files:
        log(f"day record: {day} is sealed already, earlier files {len(files)}")
        return 0
    body = {**build(env, day, now, fetch, records, problems), "missedDays": gaps}
    if now.astimezone(TEHRAN).time() < LAST_TRY and any(p.startswith("hourly") for p in body["problems"]):
        raise NotReady("the hourly prices are missing, a later run tries again")
    keep({**files, day.isoformat(): sealed(body, keys)})
    raw = (OUT / f"{day}.bin").read_bytes()
    log(f"day record: {day} read back, {summary(opened(raw, keys))}, late {body['forecasts']['late']}, "
        f"earlier files {len(files)}")
    log(f"day record: sealed sha256 {hashlib.sha256(raw).hexdigest()}")
    return 0


def main(env=None, log=print) -> int:
    env = os.environ if env is None else env
    try:
        return record(env, log, datetime.now(timezone.utc), GitHub(env), feed_sources.fetch_hansha)
    except NotReady as e:
        log(f"::error::day record: not sealed, {e}")
    except Exception as e:
        log(f"::error::day record: failed ({type(e).__name__})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
