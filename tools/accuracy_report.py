#!/usr/bin/env python3
from __future__ import annotations

import base64
import inspect
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cadence
import deploy_times
from archive_store import write_atomic
from live_close import _price

OUT_DIR = ".report-out"
FEED_DIR = ".feed-state"
REPORT_FILE = "report.bin"
REPORT_INFO = b"night-report"
PREV_DIR = ".report-prev"
COPY_FILE = "state.bin"
KEY_LEN = 32
NONCE_LEN = 12
MIN_OPEN_GAP = 300
NIGHT_GAP = 900
TRADING_DAY_SHIFT = 8 * 3600
TOTAL_SECONDS = 150
CLONE_SECONDS = 60
GAP_DAYS = 7
JUMP = 0.25
RUN_LIMIT = 5
QUALITY_RECENT_DAYS = 90
CRYPTO_JUMP = 0.5
CRYPTO_USD_GAP_DAYS = 2
CRYPTO_STABLES = frozenset({"usdt"})
PEG_TOLERANCE = 0.03
TOLERANCE_LOW = 0.01
TOLERANCE_HIGH = 0.03
SWITCH_REASONS = frozenset({"no-data", "coverage-band", "score-gain", "low-bin", "holdout", "code-share",
                            "all-conditions-met"})


def _hkdf(secret: bytes, info: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA256(), length=KEY_LEN, salt=None, info=info).derive(secret)


def valid_public_key(owner_public_b64: str) -> bool:
    try:
        return len(base64.b64decode(owner_public_b64, validate=True)) == KEY_LEN
    except (ValueError, TypeError):
        return False


def encrypt_report(owner_public_b64: str, payload: bytes) -> bytes:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    owner = X25519PublicKey.from_public_bytes(base64.b64decode(owner_public_b64, validate=True))
    ephemeral = X25519PrivateKey.generate()
    key = _hkdf(ephemeral.exchange(owner), REPORT_INFO)
    nonce = os.urandom(NONCE_LEN)
    public = ephemeral.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(public + nonce + AESGCM(key).encrypt(nonce, payload, None))


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, data)


def tehran_date(now: float) -> str:
    return cadence.local_time(now - TRADING_DAY_SHIFT).date().isoformat()


def artifact_name(now: float) -> str:
    return f"report-{tehran_date(now)}"


def artifact_exists(env, name: str, runner=subprocess.run) -> bool | None:
    repo = env.get("GITHUB_REPOSITORY", "")
    if not repo:
        return None
    try:
        done = runner(
            ["gh", "api", f"repos/{repo}/actions/artifacts?name={name}&per_page=100",
             "--jq", "[.artifacts[] | select(.expired == false)] | length"],
            capture_output=True, text=True, timeout=30, check=False)
        if done.returncode != 0:
            return None
        return int(done.stdout.strip() or "0") > 0
    except Exception:
        return None


def window_too_close(now: float) -> bool:
    if cadence.in_day_window(now) or cadence.next_day_open(now) - now < MIN_OPEN_GAP:
        return True
    return cadence.in_night_slot(now) or cadence.next_night_start(now) - now < NIGHT_GAP


def check(env, now: float, log, runner=subprocess.run) -> bool:
    name = artifact_name(now)
    skip = False
    if window_too_close(now):
        skip = True
        log("report: skipped (window close)")
    elif str(env.get("REPORT_FORCE", "")).lower() != "true":
        found = artifact_exists(env, name, runner)
        if found is None or found:
            skip = True
            log("report: skipped (already done or unknown)")
    _emit(env, skip=skip, name=name)
    return skip


def _close(entry):
    try:
        buy, sell = entry
    except (TypeError, ValueError):
        return None
    price = sell if sell is not None else buy
    return price if _price(price) else None


def quality(series: dict, today=None, gap_days=GAP_DAYS, jump=JUMP, run_limit=RUN_LIMIT) -> dict:
    days = []
    bad_dates = 0
    for key in sorted(series):
        try:
            days.append((date.fromisoformat(key), _close(series[key])))
        except (ValueError, TypeError):
            bad_dates += 1
    gaps = bad_close = jumps = runs = 0
    recent = False
    last = today or (days[-1][0] if days else None)
    cutoff = last - timedelta(days=QUALITY_RECENT_DAYS) if last else None
    previous_day = None
    previous_close = None
    run = 1
    for day, close in days:
        fresh = cutoff is not None and day >= cutoff
        if previous_day is not None and (day - previous_day).days > gap_days:
            gaps += 1
            recent = recent or fresh
        previous_day = day
        if close is None or not close > 0:
            bad_close += 1
            recent = recent or fresh
            previous_close = None
            run = 1
            continue
        if previous_close is not None:
            if abs(close / previous_close - 1) > jump:
                jumps += 1
                recent = recent or fresh
            if close == previous_close:
                run += 1
                if run == run_limit + 1:
                    runs += 1
                recent = recent or (fresh and run > run_limit)
            else:
                run = 1
        previous_close = close
    out = {"days": len(days), "gaps": gaps, "badCloses": bad_close, "jumps": jumps, "flatRuns": runs,
           "badDates": bad_dates}
    out["issues"] = bool(gaps or bad_close or jumps or runs or bad_dates)
    out["recentIssues"] = recent
    return out


def crypto_quality(code: str, quote: str, points: list, daily: dict, today) -> dict:
    import crypto_history
    import gheymat_forecast as fc
    series = {p["date"]: [p["price"], p["price"]] for p in points}
    stable = code in CRYPTO_STABLES
    out = quality(series, today, gap_days=CRYPTO_USD_GAP_DAYS if quote == "usd" else GAP_DAYS,
                  jump=JUMP if stable else CRYPTO_JUMP,
                  run_limit=len(series) if stable else RUN_LIMIT)
    off = []
    if stable and quote == "toman":
        for day, (price, _) in series.items():
            rate = crypto_history.usd_close(daily, day)
            if rate and _number(price) and abs(price / rate - 1) > PEG_TOLERANCE:
                off.append(date.fromisoformat(day))
    cutoff = today - timedelta(days=QUALITY_RECENT_DAYS)
    out["offPeg"] = len(off)
    out["issues"] = out["issues"] or bool(off)
    out["recentIssues"] = out["recentIssues"] or any(day >= cutoff for day in off)
    closes = fc.clean_series(points)
    out["stale"] = not closes or (today - closes[-1][0]).days > GAP_DAYS
    out["short"] = not closes or len(fc.Series(closes).returns_for(None)) < fc.MIN_RETURNS_FOR_BAND
    return out


def crypto_history_scan(pages: Path, daily: dict, today) -> dict:
    import gheymat_reader
    import gheymat_seal
    sealer = gheymat_reader.Reader.from_env()
    rows = json.loads(Path(__file__).with_name("instruments.json").read_text(encoding="utf-8"))
    codes: dict = {}
    missing = []
    unreadable = []
    for row in rows:
        if row.get("kind") != "crypto":
            continue
        code = row["code"]
        logical = f"v1/history/{code}"
        doc = gheymat_seal.load_published(pages, logical, sealer)
        if doc is None:
            present = (pages / logical).exists() or bool(sealer and (pages / sealer.opaque_path(logical)).exists())
            (unreadable if present else missing).append(code)
            continue
        try:
            codes[code] = crypto_quality(code, row["quote"], doc["points"], daily, today)
        except Exception:
            unreadable.append(code)
    return {"codes": codes, "missing": missing, "unreadable": unreadable}


def cross_check(daily_codes: dict, live: dict) -> dict:
    per_code: dict = {}
    compared = over_low = over_high = 0
    for day in sorted(live or {}):
        prices = live[day]
        if not isinstance(prices, dict):
            continue
        for code, price in prices.items():
            series = daily_codes.get(code)
            archive = _close(series.get(day)) if isinstance(series, dict) and day in series else None
            if archive is None or not archive > 0:
                continue
            if not isinstance(price, (int, float)) or isinstance(price, bool) or not price > 0:
                continue
            diff = abs(archive / price - 1)
            compared += 1
            over_low += diff > TOLERANCE_LOW
            over_high += diff > TOLERANCE_HIGH
            per_code.setdefault(code, {})[day] = diff
    return {"compared": compared, "over1": over_low, "over3": over_high, "codes": per_code}


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _track_totals(records: list, keep) -> dict:
    out = {"scored": 0, "hits": 0, "rate": None, "codes": {}, "above": 0, "below": 0, "days": 0,
           "lowDays": 0, "score": None, "unscorable": 0}
    if not records:
        return out
    import forecast_track
    import gheymat_forecast as fc
    newest = max(filter(None, (forecast_track._day(r.get("date")) for r in records)), default=None)
    grace = timedelta(days=forecast_track.FINAL_AFTER_DAYS)
    by_date: dict = {}
    scores = []
    for record in records:
        codes = record.get("codes")
        if not isinstance(codes, dict):
            continue
        for code, entry in codes.items():
            if not keep(code) or not isinstance(entry, dict):
                continue
            if entry.get("actual") is None:
                target = forecast_track._day(entry.get("target"))
                overdue = target is not None and newest is not None and target + grace < newest
                out["unscorable"] += bool(entry.get("final") or overdue)
                continue
            if not isinstance(entry.get("hit"), bool):
                continue
            above = int(_number(entry.get("actual")) and _number(entry.get("high")) and entry["actual"] > entry["high"])
            below = int(_number(entry.get("actual")) and _number(entry.get("low")) and entry["actual"] < entry["low"])
            slot = out["codes"].setdefault(code, {"scored": 0, "hits": 0, "above": 0, "below": 0})
            for target in (slot, out):
                target["scored"] += 1
                target["hits"] += entry["hit"]
                target["above"] += above
                target["below"] += below
            if all(_number(entry.get(k)) for k in ("low", "high", "actual")) and entry["actual"] > 0:
                scores.append(fc.interval_score(entry["low"], entry["high"], entry["actual"]) / entry["actual"])
            if isinstance(record.get("date"), str):
                day = by_date.setdefault(record["date"], [0, 0])
                day[0] += 1
                day[1] += entry["hit"]
    out["days"] = len(by_date)
    out["lowDays"] = sum(1 for scored, hits in by_date.values() if hits < scored / 2)
    if scores:
        out["score"] = sum(scores) / len(scores)
    if out["scored"]:
        out["rate"] = out["hits"] / out["scored"]
    return out


def track_stats(feed_dir, env) -> dict:
    records: list = []
    crypto: set = set()
    try:
        import forecast_track
        import headline_log
        keys = headline_log.state_keys(env, forecast_track.INFO)
        path = Path(feed_dir) / forecast_track.FILE_NAME
        if keys and path.is_file():
            rows = json.loads(Path(__file__).with_name("instruments.json").read_text(encoding="utf-8"))
            crypto = {row["code"] for row in rows if row.get("kind") == "crypto"}
            records = forecast_track._decrypt(keys, path.read_bytes())
    except Exception:
        records = []
    return {**_track_totals(records, lambda code: code not in crypto),
            "crypto": _track_totals(records, lambda code: code in crypto)}


def live_closes(feed_dir, env) -> dict:
    try:
        import live_close
        key = live_close.derive_key(env)
        if key is None:
            return {}
        found = live_close.read(feed_dir, key)
        return found if isinstance(found, dict) else {}
    except Exception:
        return {}


def evaluate_code(code: str, series: dict, today, generated_at: str) -> dict:
    import forecast_eval
    import forecast_report
    import gheymat_forecast as fc
    points = forecast_report.points_from_daily(series)
    diag = forecast_report.diagnose(points, today)
    doc, reason = fc.build_forecast(code, points, today, generated_at)
    compared = forecast_eval.compare(points)
    kwargs = {}
    if "n_perm" in inspect.signature(forecast_eval.regimes).parameters:
        kwargs["n_perm"] = 0
    analysis = forecast_eval.regimes({"codes": {code: series}}, [code], **kwargs).get("codes", {}).get(code)
    return {"diag": diag, "pass": doc is not None, "reason": reason, "compare": compared, "regime": analysis}


def fetch_daily(env, workdir: str, seconds: int = CLONE_SECONDS):
    import gheymat_reader
    import gheymat_seal
    repo = env.get("GITHUB_REPOSITORY", "")
    if not repo:
        return None
    target = os.path.join(workdir, "pages")
    done = subprocess.run(
        ["git", "clone", "-q", "--depth", "1", "--branch", "gh-pages", f"https://github.com/{repo}.git", target],
        capture_output=True, timeout=seconds, check=False)
    if done.returncode != 0:
        return None
    return gheymat_seal.load_published(Path(target), "v1/daily.json", gheymat_reader.Reader.from_env())


def _today(now: float, latest: str | None):
    try:
        import gheymat_ai
        return gheymat_ai.default_today(datetime.fromtimestamp(now, timezone.utc))
    except Exception:
        return date.fromisoformat(latest) if latest else date.today()


def _latest_date(daily: dict) -> str | None:
    latest = None
    for series in (daily.get("codes") or {}).values():
        if isinstance(series, dict) and series:
            last = max(series)
            if latest is None or last > latest:
                latest = last
    return latest


def _pooled(results: dict) -> float | None:
    hit = total = 0.0
    for r in results.values():
        d = r.get("diag") or {}
        if d.get("coverage") is not None and d.get("weeks"):
            hit += d["coverage"] * d["weeks"]
            total += d["weeks"]
    return hit / total if total else None


def _verdict(results: dict):
    import forecast_eval
    try:
        return forecast_eval.verdict({c: r.get("regime") for c, r in results.items()})
    except Exception:
        return None


def switch_line(result: dict) -> str:
    verdict = result.get("verdict")
    if verdict == "PASS" and result.get("reason") == "all-conditions-met":
        return "report: switch=PASS reason=all-conditions-met"
    if verdict == "FAIL" and result.get("reason") in SWITCH_REASONS and result["reason"] != "all-conditions-met":
        return f"report: switch=FAIL reason={result['reason']}"
    if verdict == "PARTIAL":
        return "report: switch=PARTIAL"
    return "report: switch=NA"


def _undecided(verdict: str, challenger=None, since=None) -> dict:
    return {"verdict": verdict, "reason": None, "pooled": 0, "challenger": challenger, "since": since,
            "stats": None, "watched": {}, "watchedPartial": False}


def _decided(forecast_eval, default_rows: dict, other_rows: dict):
    decision = forecast_eval.switch_decision(default_rows, other_rows)
    reason = decision.get("reason")
    passed = reason == "all-conditions-met"
    if reason not in SWITCH_REASONS or passed != (decision.get("switch") is True):
        return None
    return ("PASS" if passed else "FAIL"), reason


def _watched_outcomes(forecast_eval, fc, points_by_code: dict, default_rows: dict, clock, started: float):
    watched: dict = {}
    for method in fc.WATCHED:
        try:
            rows: dict = {}
            for code, points in points_by_code.items():
                if clock() - started >= TOTAL_SECONDS:
                    return watched, True
                found = forecast_eval.switch_rows_many(points, (method,)).get(method)
                if found:
                    rows[code] = found
            paired = {code: default_rows[code] for code in rows}
            decided = _decided(forecast_eval, paired, rows)
            if decided is None:
                continue
            watched[method] = {"verdict": decided[0], "reason": decided[1],
                               "stats": forecast_eval.switch_stats(paired, rows, since=None)}
        except Exception:
            continue
    return watched, False


def switch_outcome(daily: dict, codes: list, partial: bool, clock, started: float) -> dict:
    challenger = since = None
    try:
        import forecast_eval
        import forecast_report
        import gheymat_forecast as fc
        challenger = fc.CHALLENGER
        since = fc.CHALLENGER_SINCE.isoformat()
        if partial:
            return _undecided("PARTIAL", challenger, since)
        default_rows: dict = {}
        challenger_rows: dict = {}
        points_by_code: dict = {}
        for code in codes:
            series = daily["codes"][code]
            if not isinstance(series, dict) or not series:
                continue
            if clock() - started >= TOTAL_SECONDS:
                return _undecided("PARTIAL", challenger, since)
            points = forecast_report.points_from_daily(series)
            found = forecast_eval.switch_rows_many(points, (fc.DEFAULT_METHOD, challenger))
            if clock() - started >= TOTAL_SECONDS:
                return _undecided("PARTIAL", challenger, since)
            if found.get(fc.DEFAULT_METHOD) and found.get(challenger):
                default_rows[code] = found[fc.DEFAULT_METHOD]
                challenger_rows[code] = found[challenger]
                points_by_code[code] = points
        decided = _decided(forecast_eval, default_rows, challenger_rows)
        if decided is None:
            return _undecided("NA", challenger, since)
        result = {"verdict": decided[0], "reason": decided[1], "pooled": len(default_rows),
                  "challenger": challenger, "since": since,
                  "stats": forecast_eval.switch_stats(default_rows, challenger_rows, since=fc.CHALLENGER_SINCE),
                  "watched": {}, "watchedPartial": False}
        try:
            result["watched"], result["watchedPartial"] = _watched_outcomes(
                forecast_eval, fc, points_by_code, default_rows, clock, started)
        except Exception:
            pass
        return result
    except Exception:
        return _undecided("NA", challenger, since)


def _emit(env, **values) -> None:
    path = env.get("GITHUB_OUTPUT", "")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            for k, v in values.items():
                text = ("true" if v else "false") if isinstance(v, bool) else str(v)
                handle.write(f"{k}={text}\n")
    except OSError:
        pass


def _log_extent(path: Path, keys) -> tuple[str, int] | None:
    import forecast_track
    try:
        records = forecast_track._decrypt(keys, path.read_bytes())
    except Exception:
        return None
    if not records:
        return None
    return (min(r["date"] for r in records),
            sum(len(r["codes"]) for r in records if isinstance(r.get("codes"), dict)))


def copy_log(feed_dir, env, log) -> None:
    try:
        import forecast_track
        import headline_log
        keys = headline_log.state_keys({headline_log.STATE_ENV: env.get(headline_log.STATE_ENV) or ""},
                                       forecast_track.INFO)
        if not keys:
            return
        live = Path(feed_dir) / forecast_track.FILE_NAME
        previous = Path(env.get("REPORT_PREV_DIR", PREV_DIR)) / COPY_FILE
        before = _log_extent(previous, keys)
        now = _log_extent(live, keys)
        behind = before is not None and (now is None or now[0] > before[0] or now[1] < before[1])
        if behind or (before is None and previous.exists()):
            log("::warning::state copy is behind the last one")
        if behind or now is None:
            return
        _write_atomic(Path(env.get("REPORT_OUT_DIR", OUT_DIR)) / COPY_FILE, live.read_bytes())
        _emit(env, copy=True)
    except Exception as e:
        log(f"report: state copy failed ({type(e).__name__})")


def build(env, daily: dict, now: float, log, clock, started: float, feed_dir,
          crypto: dict | None) -> tuple[dict, dict]:
    codes = sorted(daily["codes"])
    latest = _latest_date(daily)
    today = _today(now, latest)
    generated_at = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    results: dict = {}
    partial = False
    for code in codes:
        if clock() - started >= TOTAL_SECONDS:
            partial = True
            break
        try:
            results[code] = evaluate_code(code, daily["codes"][code], today, generated_at)
        except Exception as e:
            log(f"report: code evaluation failed ({type(e).__name__})")
    switch = switch_outcome(daily, codes, partial, clock, started)
    log(switch_line(switch))
    spread = None
    try:
        import range_eval
        spread = range_eval.evaluate(daily["codes"], today, clock,
                                     min(started + TOTAL_SECONDS, clock() + range_eval.RANGE_SECONDS))
        for line in range_eval.lines(spread):
            log(line)
    except Exception as e:
        log(f"report: range failed ({type(e).__name__})")
    scan = {c: quality(daily["codes"][c], today) for c in codes if isinstance(daily["codes"][c], dict)}
    track = track_stats(feed_dir, env)
    cross = cross_check(daily["codes"], live_closes(feed_dir, env))
    import forecast_learner
    import price_check
    import weekly_shadow
    weekly = weekly_shadow.report(feed_dir, env, daily, log)
    pooled = _pooled(results)
    body = {"generated": generated_at, "historyDate": latest, "partial": partial, "codes": results,
            "quality": scan, "regimeVerdict": _verdict(results), "pooledCoverage": pooled, "track": track,
            "archiveVsLive": cross, "switch": switch, "range": spread, "cryptoHistory": crypto,
            "weekly": weekly, "learner": forecast_learner.report(feed_dir, env, log),
            "priceCheck": price_check.report(feed_dir, env, log)}
    withheld: dict = {}
    for r in results.values():
        if not r.get("pass") and isinstance(r.get("reason"), str):
            withheld[r["reason"]] = withheld.get(r["reason"], 0) + 1
    summary = {"codes": len(results), "passing": sum(1 for r in results.values() if r.get("pass")),
               "pooled": pooled, "issues": sum(1 for q in scan.values() if q["issues"]),
               "scored": track["scored"], "inside": track["hits"], "above": track["above"],
               "below": track["below"], "partial": partial,
               "recent": sum(1 for q in scan.values() if q["recentIssues"]), "days": track["days"],
               "lowDays": track["lowDays"], "compared": cross["compared"], "over1": cross["over1"],
               "over3": cross["over3"], "withheld": withheld}
    return body, summary


def run(env, now: float, log, clock) -> int:
    started = clock()
    if window_too_close(now):
        log("report: skipped (window close)")
        _emit(env, report=False, evaluated=False)
        return 0
    feed_dir = env.get("REPORT_FEED_DIR", FEED_DIR)
    copy_log(feed_dir, env, log)
    pub = (env.get("GHEYMAT_OWNER_PUBKEY") or "").strip()
    if pub and not valid_public_key(pub):
        log("report: skipped (invalid key)")
        _emit(env, report=False, evaluated=False)
        return 0
    deploys = deploy_times.report(feed_dir, now, log)
    try:
        with tempfile.TemporaryDirectory() as work:
            daily = fetch_daily(env, work)
            crypto = None
            if isinstance(daily, dict) and isinstance(daily.get("codes"), dict):
                try:
                    crypto = crypto_history_scan(Path(work) / "pages", daily,
                                                 _today(now, _latest_date(daily)))
                except (Exception, SystemExit) as e:
                    log(f"report: crypto history failed ({type(e).__name__})")
    except (Exception, SystemExit) as e:
        log(f"report: history failed ({type(e).__name__})")
        daily = None
    if not isinstance(daily, dict) or not isinstance(daily.get("codes"), dict) or not daily["codes"]:
        log("report: skipped (history unavailable)")
        _emit(env, report=False, evaluated=False)
        return 0
    body, summary = build(env, daily, now, log, clock, started, feed_dir, crypto)
    body["deploys"] = deploys
    exported = False
    if pub:
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
        _write_atomic(Path(env.get("REPORT_OUT_DIR", OUT_DIR)) / REPORT_FILE, encrypt_report(pub, payload))
        exported = True
    else:
        log("report not exported (no key)")
    log(f"report: codes={summary['codes']} passing={summary['passing']} "
        f"quality_issues={summary['issues']} live_scored={summary['scored']} "
        f"live_inside={summary['inside']} live_above={summary['above']} live_below={summary['below']} "
        f"seconds={int(clock() - started)} partial={'yes' if summary['partial'] else 'no'}")
    log(f"report: checks quality_recent={summary['recent']} archive_compared={summary['compared']} "
        f"archive_over1={summary['over1']} archive_over3={summary['over3']} "
        f"live_days={summary['days']} live_low_days={summary['lowDays']}")
    if crypto is not None:
        found = crypto["codes"].values()
        log(f"report: crypto codes={len(found)} missing={len(crypto['missing'])} "
            f"unreadable={len(crypto['unreadable'])} "
            f"quality_issues={sum(q['issues'] for q in found)} "
            f"quality_recent={sum(q['recentIssues'] for q in found)} "
            f"stale={sum(q['stale'] for q in found)} short={sum(q['short'] for q in found)}")
    if summary["withheld"]:
        log("report: withheld " + " ".join(f"{k}={n}" for k, n in sorted(summary["withheld"].items())))
    _emit(env, report=exported, evaluated=True)
    return 0


def main(argv=None, environ=None, now=None, log=print, clock=time.monotonic) -> int:
    argv = sys.argv[1:] if argv is None else argv
    environ = os.environ if environ is None else environ
    now = time.time() if now is None else now
    try:
        if "--check" in argv:
            check(environ, now, log)
            return 0
        return run(environ, now, log, clock)
    except (Exception, SystemExit) as e:
        log(f"report: failed ({type(e).__name__})")
        _emit(environ, report=False, evaluated=False, **({"skip": True} if "--check" in argv else {}))
        return 0


if __name__ == "__main__":
    sys.exit(main())
