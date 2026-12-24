#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import sys
import tempfile
import traceback
import zipfile
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from time import sleep as pause
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import next_day_range as nd

sys.path.insert(0, str(nd.ROOT / "tools"))
import gheymat_reader
import gheymat_seal
import headline_log
import next_day

fc = nd.fc
TEHRAN = ZoneInfo("Asia/Tehran")
API = "https://api.github.com/repos/"
INFO = b"next-day-ranges"
ARTIFACT = "next-day-ranges"
RECORD_START, RECORD_END = date(2026, 12, 24), date(2027, 9, 30)
LOOKS = (24, 100)
INSIDE = (0.75, 0.85)
TRIES = 3
OPENING = time(8, 0)
DAY = timedelta(days=1)


class GitHub:
    def __init__(self, env, http=requests):
        self.base, self.token, self.http = f"{API}{env['GITHUB_REPOSITORY']}", env["GH_TOKEN"], http

    def get(self, path: str, accept: str = "application/vnd.github+json", **params):
        url = path if path.startswith("https://") else self.base + path
        resp = self.http.get(url, params=params, timeout=(5, 30),
                             headers={"Authorization": f"Bearer {self.token}", "Accept": accept})
        resp.raise_for_status()
        return resp


def published(hub: GitHub):
    sealer = gheymat_reader.Reader.from_env()
    ref = hub.get("/git/ref/heads/gh-pages").json()["object"]["sha"]

    def read(logical: str):
        path = sealer.opaque_path(logical)
        found = hub.get(f"/contents/{path}", accept="application/vnd.github.raw+json", ref=ref)
        with tempfile.TemporaryDirectory() as work:
            saved = Path(work) / path
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(found.content)
            return gheymat_seal.load_published(Path(work), logical, sealer)

    return read


def closes_until(codes: dict, last: date) -> dict:
    return {code: {d: p for d, p in fc.clean_series(nd.gheymat_ai.points_from_series(series)) if d <= last}
            for code, series in sorted(codes.items())}


def next_opening(day: date) -> datetime:
    after = day + DAY
    while after.weekday() == fc.FRIDAY:
        after += DAY
    return datetime.combine(after, OPENING, TEHRAN)


def forecast(daily: dict, docs: dict, now: datetime, checked: bool = True) -> dict | None:
    day = next_day.finished_day(now)
    codes = next_day.made(daily, docs, day) if not checked or now < next_opening(day) else {}
    return {"basis": day.isoformat(), "made": now.isoformat(), "codes": codes} if codes else None


def first_of_each_day(sealed: list[dict]) -> list[dict]:
    out: dict = {}
    for doc in sorted(sealed, key=lambda d: d["stored"]):
        out.setdefault(doc["basis"], doc)
    return list(out.values())


def misses(rows: list[dict]) -> dict:
    out = {}
    for name in nd.NAMES:
        by_day: dict = {}
        for row in rows:
            low, high = row["bands"][name]
            by_day.setdefault(row["day"], []).append((row["moved"] > high, row["moved"] < low))
        shares = [[nd.fmean(side) for side in zip(*found)] for found in by_day.values()]
        out[name] = {side: {"codeDays": sum(found[k] for day in by_day.values() for found in day),
                            "share": nd.fmean(day[k] for day in shares) if shares else None}
                     for k, side in enumerate(("above", "below"))}
    return out


def looks(rows: list[dict]) -> dict:
    counted = [r for r in rows if r["straight"]]
    days, out = sorted({r["day"] for r in counted}), {"countedDays": len({r["day"] for r in counted})}
    for size in LOOKS:
        if len(days) >= size:
            found = nd.measure([r for r in counted if r["day"] <= days[size - 1]])["follows"]
            out[f"look{size}"] = {**found, "passes": INSIDE[0] <= found["coverage"] <= INSIDE[1] and found["gain"] > 0}
    return out


def score(sealed: list[dict], codes: dict, problems: list[dict]) -> dict:
    closes = closes_until(codes, date.max)
    days, rows, used, late, gaps = nd.open_days(closes), [], [], [], []
    counted = {b for a, b in zip(days, days[1:]) if b - a == DAY and RECORD_START < b <= RECORD_END}
    for doc in first_of_each_day(sealed):
        basis = date.fromisoformat(doc["basis"])
        target = next((d for d in days if d > basis), None)
        if target is None:
            continue
        if stored_at(doc) >= datetime.combine(target, OPENING, TEHRAN):
            late.append(doc["basis"])
            continue
        used.append({"basis": doc["basis"], "target": target.isoformat(), "stored": doc["stored"],
                     "sha256": doc["sha256"]})
        for code, made in doc["codes"].items():
            prices = closes.get(code, {})
            if basis in prices:
                gaps.append(abs(prices[basis] / made["basis"] - 1))
            if target in prices and abs(moved := math.log(prices[target] / made["basis"])) <= nd.WRONG_UNIT:
                rows.append({"code": code, "day": target, "moved": moved, "state": made["state"],
                             "still": made["still"], "bands": made["bands"], "straight": target in counted})
    expected = sorted(d.isoformat() for d in counted)
    without = sorted(set(expected) - {u["target"] for u in used})
    groups = {"all": rows, "coins": [r for r in rows if r["code"] in fc.COINS],
              "currencies": [r for r in rows if r["code"] not in fc.COINS]}
    return {"files": used, "late": late, "problems": problems, "basisGap": nd.fmean(gaps) if gaps else None,
            "openDaysWithoutForecast": without, "looks": looks(rows),
            **{name: {**nd.measure(found), "openDays": len(expected), "openDaysWithoutForecast": len(without),
                      "misses": misses(found)} for name, found in groups.items()}}


def stored_at(doc: dict) -> datetime:
    return datetime.fromisoformat(doc["stored"].replace("Z", "+00:00"))


def packed(made: dict, record: list[dict], problems: list[dict], key) -> bytes:
    body = {"forecast": made, "earlier": first_of_each_day(record), "problems": problems}
    return headline_log.seal(key, json.dumps(body).encode("utf-8"))


def unpacked(raw: bytes, stored: str, key) -> tuple[list[dict], list[dict]]:
    body = json.loads(headline_log.unseal(key, raw))
    own = {**body["forecast"], "stored": stored, "sha256": hashlib.sha256(raw).hexdigest()}
    if any(not {"basis", "codes", "stored", "sha256"} <= set(doc) for doc in (own, *body["earlier"])):
        raise ValueError("record shape")
    return [*body["earlier"], own], body["problems"]


def downloaded(hub: GitHub, url: str) -> bytes:
    for attempt in range(TRIES):
        try:
            with zipfile.ZipFile(io.BytesIO(hub.get(url).content)) as archive:
                return archive.read(archive.namelist()[0])
        except (requests.RequestException, zipfile.BadZipFile):
            if attempt == TRIES - 1:
                raise
            pause(5)
    raise RuntimeError("unreachable")


def earlier_record(hub: GitHub, key, now: datetime) -> tuple[list[dict], list[dict], bool]:
    record, problems, new = {}, {}, []
    for item in hub.get("/actions/artifacts", name=ARTIFACT, per_page=100).json()["artifacts"]:
        run = item["workflow_run"]
        if item["expired"] or run["head_repository_id"] != run["repository_id"]:
            continue
        try:
            docs, known = unpacked(downloaded(hub, item["archive_download_url"]), item["created_at"], key)
        except Exception as e:
            new.append({"what": "broken", "file": item["id"], "stored": item["created_at"], "why": type(e).__name__})
            continue
        record |= {doc["sha256"]: doc for doc in docs}
        problems |= {(p["what"], p["file"]): p for p in known}
    if not record and now >= next_opening(RECORD_START):
        new.append({"what": "missing", "file": None, "stored": now.isoformat(), "why": "no earlier file"})
    fresh = [p for p in new if (p["what"], p["file"]) not in problems]
    return list(record.values()), [*problems.values(), *fresh], bool(fresh)


def report(daily: dict, docs: dict, now: datetime, log) -> None:
    record, last = next_day.day_record, next_day.finished_day(now)
    for day in (last - DAY, last):
        coins = [c for c in docs if c in fc.COINS]
        others = [c for c in docs if c not in fc.COINS]
        times = {name: sorted({f"{max((record.local(p['ts']).time() for p in record.day_points(docs[c], day)), default=time.min):%H:%M}"
                               for c in group}) for name, group in (("coins", coins), ("others", others))}
        log(f"ranges: day {day} in archive {sum(day.isoformat() in s for s in daily['codes'].values())} of {len(docs)}, "
            f"closes coins {sum(next_day.has_close(docs[c], c, day) for c in coins)} of {len(coins)}, "
            f"others {sum(next_day.has_close(docs[c], c, day) for c in others)} of {len(others)}, "
            f"moved {sum(next_day.coin_moved(daily, docs[c], c, day) for c in coins)}, "
            f"last times {times['coins'][:4]} {times['others'][:6]}, made {len(next_day.made(daily, docs, day))}")


def live(env, log, now: datetime, checked: bool) -> int:
    hub, key, folder = GitHub(env), headline_log.state_keys(env, INFO), Path(".live-out")
    read = published(hub)
    daily = read("v1/daily.json")
    codes = daily["codes"]
    made = forecast(daily, {code: read(f"v1/intraday/{code}") or {} for code in codes}, now, checked)
    if not checked:
        report(daily, {code: read(f"v1/intraday/{code}") or {} for code in codes}, now, log)
    record, problems, broken = earlier_record(hub, key, now)
    log(f"ranges: earlier record {'has a new problem' if broken else 'has an old problem' if problems else 'ok'}")
    if not checked:
        empty = {"basis": RECORD_START.isoformat(), "codes": {}}
        docs, _ = unpacked(packed(made or empty, record, problems, key), now.isoformat(), key)
        score(docs, codes, problems)
        log("ranges: rehearsal done" if made else "ranges: rehearsal empty")
        return 0
    if made is None:
        log("ranges: nothing to seal now")
    else:
        raw = packed(made, record, problems, key)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ranges.bin").write_bytes(raw)
        log(f"ranges: sealed sha256 {hashlib.sha256(raw).hexdigest()}")
    nd.seal(score(record, codes, problems), env, folder / "score")
    log("ranges: score sealed")
    return 1 if broken else 0


def main(argv=None, env=None, log=print) -> int:
    command = (sys.argv[1:] if argv is None else argv)[0]
    env = os.environ if env is None else env
    try:
        return live(env, log, datetime.now(timezone.utc), checked=command == "seal")
    except (Exception, SystemExit) as e:
        log(f"ranges: failed ({type(e).__name__})")
        nd.seal({"failed": traceback.format_exc()}, env, Path(".live-out/score"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
