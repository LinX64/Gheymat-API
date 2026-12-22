#!/usr/bin/env python3
from __future__ import annotations

import argparse
import io
import itertools
import json
import os
import sys
import threading
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import accuracy_report
import gheymat_news
import headline_export
import headline_log

MODELS = ("claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6")
LABEL_FIELDS = ("id", "title", "category", "description")
DEFAULT_LIMIT = 500
DEFAULT_WORKERS = 32
BUDGET_SECONDS = 130.0
ATTEMPTS = 3
MAX_WAIT = 20.0
FATAL_STATUSES = (400, 401, 402, 403, 404)


class Fatal(Exception):
    pass


def _spend_limit(resp) -> bool:
    try:
        return resp.json()["error"]["details"]["error_code"] == "enforced_spend_limit_reached"
    except (ValueError, KeyError, TypeError):
        return False


def _retry_wait(resp, attempt: int) -> float:
    try:
        return min(float(resp.headers.get("retry-after")), MAX_WAIT)
    except (TypeError, ValueError):
        return min(float(2 ** attempt), MAX_WAIT)


class Api:
    def __init__(self, http, cutoff: float, sleep):
        self.http, self.cutoff, self.sleep = http, cutoff, sleep
        self.stop_reasons = Counter()
        self.fatal = None

    def post(self, url, **kwargs):
        for attempt in itertools.count(1):
            try:
                resp = self.http.post(url, **kwargs)
            except requests.RequestException:
                wait = min(float(2 ** attempt), MAX_WAIT)
                if attempt >= ATTEMPTS or time.monotonic() + wait >= self.cutoff:
                    raise
                self.sleep(wait)
                continue
            status = resp.status_code
            if status in FATAL_STATUSES or (status == 429 and _spend_limit(resp)):
                self.fatal = status
                raise Fatal(status)
            if status != 429 and status < 500:
                break
            wait = _retry_wait(resp, attempt)
            if (status != 429 and attempt >= ATTEMPTS) or time.monotonic() + wait >= self.cutoff:
                break
            self.sleep(wait)
        if resp.status_code == 200:
            try:
                self.stop_reasons[str(resp.json().get("stop_reason"))] += 1
            except (ValueError, AttributeError):
                self.stop_reasons["unreadable"] += 1
        return resp


def ask(api: Api, key: str, row: dict, model: str) -> tuple[dict | None, int, int]:
    item = {"title": row["title"], "desc": row["description"], "category": row.get("category")}
    used_in = used_out = 0
    for _ in range(2):
        capture = []
        _, tokens_in, tokens_out = gheymat_news.summarize(api, key, item, capture, model=model)
        used_in, used_out = used_in + tokens_in, used_out + tokens_out
        if capture and capture[0]["model_effect"] and capture[0]["model_confidence"]:
            return ({"id": row["id"], "effect": capture[0]["model_effect"],
                     "confidence": capture[0]["model_confidence"]}, used_in, used_out)
        if time.monotonic() >= api.cutoff:
            break
    return {"id": row["id"], "effect": "unclear", "confidence": "low", "failed": True}, used_in, used_out


def predict(api: Api, key: str, rows: list[dict], model: str, workers: int):
    stop = threading.Event()

    def job(row):
        if stop.is_set() or time.monotonic() >= api.cutoff:
            return "skipped", None, 0, 0
        try:
            prediction, used_in, used_out = ask(api, key, row, model)
        except (gheymat_news.ApiError, gheymat_news.ApiStop):
            return "errors", None, 0, 0
        except Fatal:
            stop.set()
            return "errors", None, 0, 0
        except BaseException:
            stop.set()
            raise
        return "unusable" if prediction.get("failed") else "answered", prediction, used_in, used_out

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(job, rows))


def _jsonl(rows) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def archive(rows: list[dict], predictions: list[dict], model: str) -> bytes:
    labels = [{**{k: r.get(k) for k in LABEL_FIELDS}, "effect": ""} for r in rows]
    logged = [{"id": r["id"], "effect": r["model_effect"], "confidence": r["model_confidence"]} for r in rows]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("labels.jsonl", _jsonl(labels))
        z.writestr(f"predictions-{model}.jsonl", _jsonl(predictions))
        z.writestr("predictions-logged.jsonl", _jsonl(logged))
    return buffer.getvalue()


def run(args, env, http, log, sleep) -> int:
    master = headline_log.master_key(env)
    key = (env.get("ANTHROPIC_API_KEY") or "").strip()
    public = (env.get("GHEYMAT_OWNER_PUBKEY") or "").strip()
    if master is None or not key or not accuracy_report.valid_public_key(public):
        log("news compare: missing or invalid secret")
        return 2
    rows = headline_export.usable(headline_log.read_rows(args.state_dir, headline_log.derive(master)))[0]
    rows = rows[:args.limit]
    if not rows:
        log("news compare: no rows")
        return 2
    api = Api(http, time.monotonic() + BUDGET_SECONDS, sleep)
    results = predict(api, key, rows, args.model, args.workers)
    counts = Counter(r[0] for r in results)
    predictions = [r[1] for r in results if r[1]]
    if predictions:
        sealed = accuracy_report.encrypt_report(public, archive(rows, predictions, args.model))
        accuracy_report._write_atomic(Path(args.out), sealed)
    stops = "".join(f" {name}={n}" for name, n in sorted(api.stop_reasons.items()))
    log(f"news compare: model={args.model} rows={len(rows)} answered={counts['answered']} "
        f"unusable={counts['unusable']} errors={counts['errors']} skipped={counts['skipped']} "
        f"tokens_in={sum(r[2] for r in results)} tokens_out={sum(r[3] for r in results)}{stops}")
    if api.fatal is not None:
        log(f"news compare: stopped status={api.fatal}")
        return 1
    return 0 if predictions else 1


def main(argv=None, environ=None, http=None, log=print, sleep=time.sleep) -> int:
    ap = argparse.ArgumentParser(description="Ask one model about the logged headlines and seal the result.")
    ap.add_argument("--model", required=True, choices=MODELS)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    args = ap.parse_args(argv)
    try:
        return run(args, os.environ if environ is None else environ, http or requests, log, sleep)
    except Exception as e:
        log(f"news compare: failed ({type(e).__name__})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
