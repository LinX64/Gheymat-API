#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback
from datetime import date, datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import accuracy_report
import endpoints
import forecast_track
import gheymat_ai
import gheymat_news
import gheymat_seal
import headline_log
import weekly_shadow as ws

SNAPSHOTS = Path(__file__).with_name("snapshots.json")
KNOWN_UNTIL = date(2026, 10, 31)
STARTED = datetime(2026, 12, 24, tzinfo=timezone.utc)
LIMIT_USD = 15.0
BATCH_INPUT_USD = 2 / 1_000_000
BATCH_OUTPUT_USD = 10 / 1_000_000
WAIT_SECONDS = 170
POLL_SECONDS = 15
DAILY = "v1/daily.json"
LATEST = "gh-pages"
OWNER_KEY, STUDY_KEY = "GHEYMAT_OWNER_PUBKEY", "STUDY_PUBKEY"


class Snapshots:
    def __init__(self, env, sealer, http=requests):
        self.env, self.sealer, self.http = env, sealer, http

    def read(self, ref: str, logical: str):
        path = self.sealer.opaque_path(logical)
        resp = self.http.get(f"https://api.github.com/repos/{self.env['GITHUB_REPOSITORY']}/contents/{path}",
                             params={"ref": ref}, timeout=(5, 20), allow_redirects=False,
                             headers={"Authorization": f"Bearer {self.env['GH_TOKEN']}",
                                      "Accept": "application/vnd.github.raw+json"})
        if resp.status_code != 200:
            return None
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(resp.content)
            return gheymat_seal.load_published(Path(work), logical, self.sealer)


def record_of(basis: str, ref: str, logged: dict, read) -> tuple[dict, dict]:
    codes, sources = {}, {}
    for code in ws.MAIN_CODES:
        entry = (logged.get(basis, {}).get("codes") or {}).get(code)
        if entry is not None:
            codes[code], sources[code] = entry, "log"
            continue
        doc = read(ref, f"v1/ai/forecast/{code}")
        if isinstance(doc, dict) and doc["basis"]["date"] == basis:
            codes[code] = {**{k: doc[k] for k in ("target", "low", "likely", "high", "method")},
                           "basis": doc["basis"]["price"]}
            sources[code] = "published"
    clean = {code: {**entry, "actual": None, "actualDate": None, "hit": None} for code, entry in codes.items()}
    return {"date": basis, "codes": clean}, sources


def choose(week: str, pushes: list, logged: dict, news: list, read) -> dict | None:
    start, best = date.fromisoformat(week), None
    for day, pushed, ref in pushes:
        daily = read(ref, DAILY)
        if not isinstance(daily, dict):
            continue
        closes = [d for code in ws.MAIN_CODES for d in daily["codes"].get(code, {}) if week <= d < day]
        if not closes:
            continue
        basis = max(closes)
        record, sources = record_of(basis, ref, logged, read)
        wanted = ws.build_requests({"records": {basis: record}}, daily, news, start)
        allowed = 1 if (date.fromisoformat(day) - start).days >= ws.PARTIAL_FROM_DAY else len(ws.MAIN_CODES)
        found = {"week": week, "basis": basis, "pushed": pushed, "ref": ref, "record": record, "sources": sources,
                 "requests": wanted}
        if len(wanted) == len(ws.MAIN_CODES):
            return found
        if len(wanted) >= allowed and (best is None or len(wanted) > len(best["requests"])):
            best = found
    return best


def explain(week: str, pushes: list, logged: dict, read) -> list[str]:
    out = [f"replay: log starts {min(logged)} ends {max(logged)} days {len(logged)}"]
    for day, _, ref in pushes[::4]:
        daily = read(ref, DAILY)
        if not isinstance(daily, dict):
            out.append(f"replay:   {day} unreadable")
            continue
        last = {c: max(daily["codes"].get(c) or {"none": 0}) for c in ws.MAIN_CODES}
        ends = {c: gheymat_ai.points_from_series(daily["codes"].get(c, {}))[-1:] for c in ws.MAIN_CODES}
        entries = {c: (logged.get(last[c], {}).get("codes") or {}).get(c) for c in ws.MAIN_CODES}
        docs = {c: read(ref, f"v1/ai/forecast/{c}") for c in ws.MAIN_CODES}
        same = sum(bool(e and ends[c] and e.get("basis") == ends[c][0]["price"]) for c, e in entries.items())
        out.append(f"replay:   {day} last {sorted(set(last.values()))} logged {sum(map(bool, entries.values()))} "
                   f"same price {same} docs {sorted({d['basis']['date'] if d else 'none' for d in docs.values()})}")
    return out


def prepare(env, folder: Path, log, read=None) -> int:
    if read is None:
        read = Snapshots(env, gheymat_seal.Sealer.from_env()).read
    state_dir = env["GHEYMAT_STATE_DIR"]
    path = Path(state_dir) / forecast_track.FILE_NAME
    logged = {r["date"]: r for r in
              forecast_track._decrypt(headline_log.state_keys(env, forecast_track.INFO), path.read_bytes())}
    news = headline_log.read_rows(state_dir, headline_log.state_keys(env))
    weeks = []
    for week, pushes in json.loads(SNAPSHOTS.read_text(encoding="utf-8")).items():
        found = choose(week, pushes, logged, news, read)
        if found is None:
            log(f"replay: week {week} left out")
            for line in explain(week, pushes, logged, read):
                log(line)
            continue
        weeks.append(found)
        items = len(ws.news_lines(news, date.fromisoformat(found["basis"])))
        size = max(len(json.dumps(r, ensure_ascii=False).encode("utf-8")) for r in found["requests"])
        used = [found["sources"][r["custom_id"].split("_")[0]] for r in found["requests"]]
        log(f"replay: week {week} basis {found['basis']} ready {len(used)} of {len(ws.MAIN_CODES)} "
            f"logged {used.count('log')} published {used.count('published')} news {items} bytes {size}")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plan.json").write_text(json.dumps({"weeks": weeks, "daily": read(LATEST, DAILY)}), encoding="utf-8")
    requests_ = asked(weeks)
    log(f"replay: prompt {ws.PROMPT_ID} requests {len(requests_)} ceiling {ceiling(requests_):.2f}")
    return 0


def asked(weeks: list[dict]) -> list[dict]:
    return [request for week in weeks for request in week["requests"]]


def ceiling(wanted: list) -> float:
    return len(wanted) * ws.WORST_REQUEST_USD


def ask(env, folder: Path, log, http=requests, clock=time.monotonic, sleep=time.sleep) -> int:
    weeks = json.loads((folder / "plan.json").read_text(encoding="utf-8"))["weeks"]
    wanted, key = asked(weeks), env["ANTHROPIC_API_KEY"].strip()
    if (not wanted or ceiling(wanted) > LIMIT_USD or any(r["params"]["model"] != ws.MODEL for r in wanted)
            or any(date.fromisoformat(w["basis"]) <= KNOWN_UNTIL for w in weeks)):
        raise ws.Stop("plan")
    batches, _ = ws.recent_batches(http, key)
    mine = [b for b in batches if b["at"] >= STARTED]
    if not mine:
        mine = [json.loads(ws.call(http, "POST", endpoints.AI_BATCHES, key, {"requests": wanted}))]
        log(f"replay: asked for {len(wanted)}")
    if len(mine) != 1 or sum(mine[0]["request_counts"].values()) != len(wanted):
        raise ws.Stop("other batch")
    batch, end = mine[0], clock() + WAIT_SECONDS
    while batch["processing_status"] != "ended":
        if clock() >= end:
            raise ws.Stop("waiting")
        sleep(POLL_SECONDS)
        batch = json.loads(ws.call(http, "GET", f"{endpoints.AI_BATCHES}/{batch['id']}", key))
    text = ws.call(http, "GET", f"{endpoints.AI_BATCHES}/{batch['id']}/results", key)
    lines = [json.loads(line) for line in text.splitlines() if line.strip()]
    if {line["custom_id"] for line in lines} != {r["custom_id"] for r in wanted}:
        raise ws.Stop("other answers")
    (folder / "answers.json").write_text(json.dumps(lines), encoding="utf-8")
    log(f"replay: answers {sum(line['result']['type'] == 'succeeded' for line in lines)} of {len(wanted)}")
    return 0


def cost(lines: list[dict]) -> dict:
    used = [line["result"]["message"]["usage"] for line in lines if line["result"].get("message")]
    tokens = {k: sum(u.get(k) or 0 for u in used) for k in
              ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
    return {**tokens, "usd": tokens["input_tokens"] * BATCH_INPUT_USD + tokens["output_tokens"] * BATCH_OUTPUT_USD}


def score(plan: dict, lines: list[dict]) -> dict:
    answers = {line["custom_id"]: line for line in lines}
    records, rejected = [], []
    for week in plan["weeks"]:
        pushed = gheymat_news.parse_date(week["pushed"])
        entries = {}
        for request in week["requests"]:
            found = ws.entry_of(answers[request["custom_id"]], week["record"], {"at": pushed}, pushed)
            if found is None:
                rejected.append(request["custom_id"])
            else:
                entries[found[0]] = found[1]
        records.append({**week["record"], ws.KEY: entries})
    result = ws.compare(records, plan["daily"])
    rows = result["rows"]
    result["byWeek"] = {d: ws.scores([r for r in rows if r["basisDate"] == d]) for d in
                        sorted({r["basisDate"] for r in rows})}
    result["byCode"] = {c: ws.scores([r for r in rows if r["code"] == c]) for c in sorted({r["code"] for r in rows})}
    return {"result": result, "rejected": rejected, "cost": cost(lines),
            "stops": [line["result"].get("message", {}).get("stop_reason", line["result"]["type"]) for line in lines],
            "weeks": [{k: w[k] for k in ("week", "basis", "pushed", "ref", "sources")} for w in plan["weeks"]],
            "answers": lines}


def finish(env, folder: Path, out: Path, log) -> int:
    try:
        plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
        body = score(plan, json.loads((folder / "answers.json").read_text(encoding="utf-8")))
        code = 0
    except Exception:
        body, code = {"failed": traceback.format_exc()}, 1
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    sealed = 0
    for name in (OWNER_KEY, STUDY_KEY):
        key = (env.get(name) or "").strip()
        if accuracy_report.valid_public_key(key):
            accuracy_report._write_atomic(out / name.split("_")[-2].lower() / "result.bin",
                                          accuracy_report.encrypt_report(key, payload))
            sealed += 1
    log(f"replay: scored {'yes' if code == 0 else 'no'} sealed {sealed}")
    return code


def main(argv=None, env=None, log=print) -> int:
    command, folder = (sys.argv[1:] if argv is None else argv)[:2]
    env = os.environ if env is None else env
    try:
        if command == "prepare":
            return prepare(env, Path(folder), log)
        if command == "ask":
            return ask(env, Path(folder), log)
        return finish(env, Path(folder), Path(".replay-out"), log)
    except ws.Stop as e:
        log(f"replay: stopped ({e})")
    except (Exception, SystemExit) as e:
        log(f"replay: failed ({type(e).__name__})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
