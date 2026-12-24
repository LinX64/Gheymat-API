#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import time
import traceback
from datetime import date
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import accuracy_report
import gheymat_ai
import gheymat_forecast as fc
import gheymat_reader
import gheymat_seal

SNAPSHOT = "70e8b4b7e6d9475368eda33c4c8086683ebcc600"
HISTORY_END = date(2026, 12, 23)
MAX_MOVE = accuracy_report.JUMP
OWNER_KEY, STUDY_KEY = "GHEYMAT_OWNER_PUBKEY", "STUDY_PUBKEY"


def closes_of(codes: dict) -> dict:
    return {code: {d: p for d, p in fc.clean_series(gheymat_ai.points_from_series(series)) if d <= HISTORY_END}
            for code, series in sorted(codes.items())}


def changed_shares(closes: dict, codes: list[str]) -> dict:
    out, last = {}, {}
    for day in sorted({d for c in codes for d in closes[c]}):
        known = [c for c in codes if day in closes[c] and c in last]
        if known:
            out[day] = sum(closes[c][day] != last[c] for c in known) / len(known)
        last |= {c: closes[c][day] for c in codes if day in closes[c]}
    return out


def check(codes: dict) -> dict:
    closes, out = closes_of(codes), {}
    groups = {"coins": [c for c in closes if c in fc.COINS], "currencies": [c for c in closes if c not in fc.COINS]}
    for name, members in groups.items():
        shares, spread = changed_shares(closes, members), {}
        for day, share in shares.items():
            for key in (day.strftime("%a"), str(day.year)):
                row = spread.setdefault(key, [0] * 7)
                row[0 if share == 0 else 6 if share == 1 else 1 + min(int(share * 5), 4)] += 1
        out[name] = spread
        open_days = [d for d, share in shares.items() if share >= 0.5 and d.weekday() != fc.FRIDAY]
        out[f"{name}Gaps"] = sorted(((b - a).days for a, b in zip(open_days, open_days[1:])), reverse=True)[:12]
        for code in members:
            out[code] = shape(closes[code], open_days)
    return out


def shape(prices: dict, open_days: list[date]) -> dict:
    days, years, runs, run = [d for d in open_days if d in prices], {}, [], 0
    jumps = []
    for a, b in zip(days, days[1:]):
        same, size = prices[a] == prices[b], abs(math.log(prices[b] / prices[a]))
        row = years.setdefault(b.year, [0, 0])
        row[0] += 1
        row[1] += same
        run = run + 1 if same else 0
        runs.append(run)
        if size > 0.1:
            jumps.append([b.isoformat(), round(size, 2)])
    return {"first": days[0].isoformat(), "days": len(days), "years": years, "longestRepeat": max(runs),
            "over10": len(jumps), "over25": [j for j in jumps if j[1] > MAX_MOVE]}


def fetch(env, target: Path, log, http=requests) -> int:
    sealer, logical = gheymat_reader.Reader.from_env(), "v1/daily.json"
    path = sealer.opaque_path(logical)
    resp = http.get(f"https://api.github.com/repos/{env['GITHUB_REPOSITORY']}/contents/{path}",
                    params={"ref": SNAPSHOT}, timeout=(5, 30), allow_redirects=False,
                    headers={"Authorization": f"Bearer {env['GH_TOKEN']}", "Accept": "application/vnd.github.raw+json"})
    resp.raise_for_status()
    with tempfile.TemporaryDirectory() as work:
        saved = Path(work) / path
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(resp.content)
        codes = gheymat_seal.load_published(Path(work), logical, sealer)["codes"]
    target.write_text(json.dumps(codes), encoding="utf-8")
    log(f"study: inputs ready, codes {len(codes)}")
    return 0


def seal(body: dict, env, folder: Path) -> int:
    payload, sealed = json.dumps(body, default=str).encode("utf-8"), 0
    for name in (OWNER_KEY, STUDY_KEY):
        key = (env.get(name) or "").strip()
        if accuracy_report.valid_public_key(key):
            accuracy_report._write_atomic(folder / name.split("_")[-2].lower() / "result.bin",
                                          accuracy_report.encrypt_report(key, payload))
            sealed += 1
    return sealed


COMMANDS = {"check": check}


def main(argv=None, env=None, log=print) -> int:
    command, source = (sys.argv[1:] if argv is None else argv)[:2]
    env, started, body, code = os.environ if env is None else env, time.monotonic(), {}, 0
    try:
        if command == "fetch":
            return fetch(env, Path(source), log)
        body = COMMANDS[command](json.loads(Path(source).read_text(encoding="utf-8")))
    except (Exception, SystemExit) as e:
        log(f"study: failed ({type(e).__name__})")
        body, code = {"failed": traceback.format_exc()}, 1
    if command != "fetch":
        sealed = seal(body, env, Path(".study-out") / command) if body else 0
        log(f"study: {command} sealed {sealed} seconds {time.monotonic() - started:.0f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
