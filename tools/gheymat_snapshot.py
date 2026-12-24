#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from archive_store import write_atomic
from gheymat_seal import Sealer, finite, load_published
import cadence
import crypto_history
import crypto_markets
import endpoints
import gheymat_ai
import gheymat_news
import headline_log
import news_icons
import news_summary
import live_guard
from live_close import _price
import price_check
import rate_checks
import rebuild_long_history
import usd_ticker

BASE = endpoints.RATES_PRIMARY
UA = ("Mozilla/5.0 (Linux; Android 13; SM-G981B) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Mobile Safari/537.36")
COOKIES = {"cookieconsent_status": "true", "st_bb": "0"}
TOKEN_RE = re.compile(r'param\s*[=:]\s*"([^"]+)"')
HERE = Path(__file__).resolve().parent
HANSHA = endpoints.RATES_SECOND
SOURCES_ENV = "GHEYMAT_SOURCES"
DEFAULT_SOURCES = ("hansha", "bonbast")
LIBS_ENV = "GHEYMAT_SOURCE_LIBS"
THIRD_ENV = "GHEYMAT_THIRD"
MIN_DIRECT = 29
STALE_SOURCE_SECONDS = 30 * 60
FUTURE_SLACK_SECONDS = 5 * 60


class SourceError(RuntimeError):
    pass


class SourceBlocked(SourceError):

    def __init__(self, kind: str, retry_after: int | None = None):
        super().__init__("live source blocked")
        self.kind = kind
        self.retry_after = retry_after


def _classify(r) -> None:
    outcome, kind, retry_after = live_guard.classify_response(
        r.status_code, r.text[:2000], r.headers.get("Retry-After"))
    if outcome == "blocked":
        raise SourceBlocked(kind, retry_after)
    if outcome == "failed":
        raise SourceError("live source failed")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def headers(xhr: bool = False) -> dict:
    h = {
        "user-agent": UA,
        "accept-language": "en-US,en;q=0.9",
        "referer": f"{BASE}/",
        "origin": BASE,
    }
    if xhr:
        h["x-requested-with"] = "XMLHttpRequest"
        h["content-type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        h["accept"] = "application/json, text/javascript, */*; q=0.01"
    return h


def get_token(session: requests.Session) -> str:
    r = session.get(f"{BASE}/", headers=headers(), cookies=COOKIES, timeout=20)
    _classify(r)
    m = TOKEN_RE.search(r.text)
    if not m:
        raise SourceBlocked("token")
    return m.group(1)


def fetch_raw(session: requests.Session) -> dict:
    for _ in range(2):
        token = get_token(session)
        r = session.post(f"{BASE}/json", headers=headers(True), cookies=COOKIES,
                         data={"param": token}, timeout=20)
        _classify(r)
        try:
            raw = r.json()
        except ValueError:
            raise SourceBlocked("format") from None
        if not isinstance(raw, dict):
            raise SourceBlocked("format")
        if "reset" not in raw:
            return raw
        time.sleep(2)
    raise SourceBlocked("token")


def load_instruments() -> list[dict]:
    return json.loads((HERE / "instruments.json").read_text(encoding="utf-8"))


def to_int(v) -> int | None:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n or None


def build_snapshot(raw: dict, instruments: list[dict]) -> dict:
    rates = []
    for ins in instruments:
        if ins.get("computed"):
            continue
        key = ins.get("bonbast_key")
        if not key:
            continue
        rate = {
            "code": ins["code"], "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"],
            "buy": None, "sell": None, "price": None,
            "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"], "computed": False,
            "buyRaw": None, "sellRaw": None,
        }
        if ins["kind"] == "currency":
            if usd_ticker.invalid(raw.get(f"{key}1")) or usd_ticker.invalid(raw.get(f"{key}2")):
                continue
            sell, buy = to_int(raw.get(f"{key}1")), to_int(raw.get(f"{key}2"))
            if sell is None and buy is None:
                continue
            rate["sell"], rate["buy"] = sell, buy
        elif ins["kind"] == "coin":
            if usd_ticker.invalid(raw.get(key)) or usd_ticker.invalid(raw.get(f"{key}2")):
                continue
            sell, buy = to_int(raw.get(key)), to_int(raw.get(f"{key}2"))
            if sell is None and buy is None:
                continue
            rate["sell"], rate["buy"] = sell, buy
        else:
            price = positive(raw.get(key))
            if price is None:
                continue
            rate["price"] = price
        rates.append(rate)
    return {
        "seq": int(time.time()),
        "fetchedAt": utc_now_iso(),
        "sourceModified": raw.get("last_modified"),
        "source": "bonbast",
        "flags": ["static"],
        "rates": rates,
    }


def normalize_ts(value) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if dt > now + timedelta(seconds=FUTURE_SLACK_SECONDS):
        return None
    return min(dt.astimezone(timezone.utc), now).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_seconds(stamp: str) -> float:
    dt = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds()


def positive(v) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def fetch_hansha(session: requests.Session) -> list:
    r = session.get(f"{HANSHA}/latest", headers={"user-agent": UA, "accept": "application/json"}, timeout=20)
    r.raise_for_status()
    try:
        rows = r.json()
    except ValueError:
        raise SourceError("hansha: /latest did not return JSON") from None
    if not isinstance(rows, list):
        raise SourceError("hansha: /latest is not a JSON array")
    return rows


def hansha_mark(rows: list) -> str | None:
    stamps = []
    for row in rows:
        ps = row.get("ps") if isinstance(row, dict) else None
        if isinstance(ps, list) and ps and isinstance(ps[0], dict):
            stamp = normalize_ts(ps[0].get("ts"))
            if stamp:
                stamps.append(stamp)
    return max(stamps) if stamps else None


def build_hansha_snapshot(rows: list, instruments: list[dict]) -> dict:
    by_ab = {row["ab"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("ab"), str)}
    rates, stamps = [], []
    for ins in instruments:
        if ins.get("computed") or ins["quote"] != "toman":
            continue
        row = by_ab.get(ins["code"])
        ps = row.get("ps") if isinstance(row, dict) else None
        point = ps[0] if isinstance(ps, list) and ps and isinstance(ps[0], dict) else None
        stamp = normalize_ts(point.get("ts")) if point else None
        if stamp is None:
            continue
        rate = {
            "code": ins["code"], "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"],
            "buy": None, "sell": None, "price": None,
            "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"], "computed": False,
            "buyRaw": None, "sellRaw": None,
        }
        if ins["kind"] in ("currency", "coin"):
            buy, sell = (positive((positive(point.get(k)) or 0) * ins["unit"]) for k in ("bp", "sp"))
            if buy is None or sell is None:
                continue
            rate["buy"], rate["sell"] = round(buy), round(sell)
        else:
            price = positive((positive(point.get("sp")) or 0) * ins["unit"])
            if price is None:
                continue
            rate["price"] = float(round(price))
        rates.append(rate)
        stamps.append(stamp)
    if stamps:
        newest = max(stamps)
        keep = [i for i, s in enumerate(stamps) if age_seconds(s) - age_seconds(newest) <= STALE_SOURCE_SECONDS]
        rates, stamps = [rates[i] for i in keep], [stamps[i] for i in keep]
    return {
        "seq": int(time.time()),
        "fetchedAt": min(stamps) if stamps else utc_now_iso(),
        "sourceModified": max(stamps) if stamps else None,
        "source": "hansha",
        "flags": ["static"],
        "rates": rates,
        "observed": {r["code"]: s for r, s in zip(rates, stamps)},
    }


def source_order(raw: str | None = None) -> list[str]:
    raw = os.environ.get(SOURCES_ENV, "") if raw is None else raw
    names = [n.strip().lower() for n in raw.split(",") if n.strip()]
    known = [n for n in dict.fromkeys(names) if n in DEFAULT_SOURCES]
    return known or list(DEFAULT_SOURCES)


ORDER_ENV = "GHEYMAT_ORDER"
LIVE_FIRST_FROM_ENV = "GHEYMAT_LIVE_FIRST_FROM"
LIVE_NAME = "bonbast"
PRIMARY_NAME = "hansha"
ORDER_MODES = ("default", "live-first", "primary-only")


def _explicit_sources() -> bool:
    return bool(os.environ.get(SOURCES_ENV, "").strip())


def effective_mode(now: float) -> str:
    mode = os.environ.get(ORDER_ENV, "").strip().lower()
    if mode not in ORDER_MODES:
        mode = "default"
    if mode == "default":
        raw = os.environ.get(LIVE_FIRST_FROM_ENV, "").strip()
        if raw:
            try:
                start = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                if now >= start.timestamp():
                    mode = "live-first"
            except (ValueError, OverflowError):
                pass
    return mode


def live_first_active(now: float) -> bool:
    return not _explicit_sources() and effective_mode(now) == "live-first"


def plan_sources(now: float, state: dict, primary_short: bool = False) -> list[str]:
    order = source_order()
    if not _explicit_sources():
        mode = effective_mode(now)
        if mode == "live-first":
            order = [LIVE_NAME, PRIMARY_NAME]
        elif mode == "primary-only":
            order = [PRIMARY_NAME]
    if not live_first_active(now):
        state = live_guard.new_state()
    planned = live_guard.effective_order(order, LIVE_NAME, state, now, primary_short)
    if os.environ.get(THIRD_ENV, "").strip().lower() == "on" and "third" not in planned:
        planned.append("third")
    return planned


_LIVE_STATE: dict = live_guard.new_state()
_LIVE_RUN: dict = {"outcome": None, "kind": None}


def _note_block(kind: str, retry_after, now: float | None = None) -> None:
    global _LIVE_STATE
    _LIVE_STATE = live_guard.record_block(
        _LIVE_STATE, time.time() if now is None else now, kind, retry_after)


def _note_clean() -> None:
    global _LIVE_STATE
    _LIVE_STATE = live_guard.record_clean(_LIVE_STATE, time.time())


def fetch_source(name: str, session: requests.Session, instruments: list[dict]) -> dict:
    if name == "hansha":
        snap = build_hansha_snapshot(fetch_hansha(session), instruments)
        if not snap["rates"]:
            raise SourceError("hansha: no usable rows")
        age = age_seconds(snap["sourceModified"])
        if age > STALE_SOURCE_SECONDS:
            raise SourceError(f"hansha: newest point is {int(age // 60)} min old")
        return snap
    if name == "bonbast":
        if os.environ.get(LIBS_ENV, "").strip().lower() == "on":
            import source_libs
            prices = source_libs.fetch_bonbast_prices(
                UA, COOKIES, source_error=SourceError, blocked_error=SourceBlocked)
            return source_libs.snapshot_from_prices(prices, instruments, utc_now_iso(), int(time.time()))
        return build_snapshot(fetch_raw(session), instruments)
    if name == "third":
        import source_libs
        return source_libs.third_snapshot(instruments, utc_now_iso(), int(time.time()), SourceError)
    raise SourceError(f"unknown source {name}")


def collect_sources(session: requests.Session, instruments: list[dict], order: list[str],
                    fetch=fetch_source) -> list[dict]:
    results = []
    for index, name in enumerate(order, start=1):
        wanted = instruments
        if name == "third":
            import source_libs
            covered = {r["code"] for s in results for r in s["rates"]}
            wanted = [i for i in instruments if i["code"] not in covered]
            if not any(i["code"] in source_libs.THIRD_CODES for i in wanted):
                print(f"source {index}: not needed", file=sys.stderr)
                continue
        try:
            snap = fetch(name, session, wanted)
        except (SourceError, requests.RequestException, ValueError, OverflowError) as e:
            if name == LIVE_NAME:
                if isinstance(e, SourceBlocked):
                    _note_block(e.kind, e.retry_after)
                    _LIVE_RUN.update(outcome="blocked", kind=e.kind)
                else:
                    _LIVE_RUN.update(outcome="failed",
                                     kind="timeout" if isinstance(e, requests.Timeout) else None)
            detail = str(e)
            for other_index, other in enumerate(order, start=1):
                detail = detail.replace(other, f"source {other_index}")
            print(f"source {index}: skipped ({type(e).__name__}: {detail})", file=sys.stderr)
            continue
        print(f"source {index}: {len(snap['rates'])} rates, observed {snap['fetchedAt']}")
        results.append(snap)
    return results


def combine_sources(results: list[dict], instruments: list[dict],
                    live_first: bool = False) -> tuple[dict, dict[str, int], dict[str, str]]:
    chosen: dict[str, tuple[dict, str, str]] = {}
    for snap in results:
        observed = snap.get("observed", {})
        for r in snap["rates"]:
            chosen.setdefault(r["code"], (r, snap["source"], observed.get(r["code"], snap["fetchedAt"])))
    counts: dict[str, int] = {}
    for _, src, _ in chosen.values():
        counts[src] = counts.get(src, 0) + 1
    order = [i["code"] for i in instruments if not i.get("computed")]
    rates = [chosen[c][0] for c in order if c in chosen]
    used = [s for s in results if counts.get(s["source"])]
    if not used:
        return {"seq": int(time.time()), "fetchedAt": utc_now_iso(), "sourceModified": None,
                "source": "none", "flags": ["static"], "rates": []}, {}, {}
    named = [s for s in used if s["source"] != "third"] or used
    primary = max(named, key=lambda s: counts[s["source"]])
    fetched_at = min(s["fetchedAt"] for s in used)
    if live_first:
        core = {i["code"] for i in instruments if i.get("bonbast_key") and not i.get("computed")}
        core_stamps = [chosen[c][2] for c in order if c in chosen and c in core]
        if core_stamps:
            fetched_at = min(core_stamps)
    snapshot = {
        "seq": int(time.time()),
        "fetchedAt": fetched_at,
        "sourceModified": primary["sourceModified"],
        "source": primary["source"],
        "flags": ["static"],
        "rates": rates,
    }
    return snapshot, {s["source"]: counts[s["source"]] for s in used}, {c: chosen[c][2] for c in order if c in chosen}


DIVERGE_CODES = 5
DIVERGE_PCT = 0.03
REPLACE_PCT = 0.05
WILD_FACTOR = 3
HOLD_SECONDS = 900
HOLD_GAP_SECONDS = 600
STALE_CARRY_SECONDS = 1800
GUARD_FILE = "price-guard.enc"
GUARD_INFO = b"price-guard"


def _sell_of(r: dict):
    v = r.get("sell")
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _shared_usable(r: dict | None) -> bool:
    return r is not None and _sell_of(r) is not None and isinstance(r.get("buy"), (int, float)) \
        and not isinstance(r.get("buy"), bool)


def _wild(a: float, b: float) -> bool:
    return max(a, b) > WILD_FACTOR * min(a, b)


def load_guard_state() -> tuple[tuple[Path, tuple[bytes, ...]] | None, dict]:
    state_dir = os.environ.get("GHEYMAT_STATE_DIR")
    if not state_dir:
        return None, {}
    keys = headline_log.state_keys(info=GUARD_INFO)
    if not keys:
        print("price guard: state off (no key)", file=sys.stderr)
        return None, {}
    path, key = Path(state_dir) / GUARD_FILE, keys
    try:
        return (path, key), headline_log.decrypt_row(key, path.read_text(encoding="ascii"))
    except (OSError, UnicodeDecodeError, headline_log.LogError) as e:
        print(f"price guard: state empty ({type(e).__name__})", file=sys.stderr)
        return (path, key), {}


def save_guard_state(store: tuple[Path, tuple[bytes, ...]] | None, state: dict) -> bool:
    if store is None:
        return False
    path, key = store
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(headline_log.encrypt_row(key, state), encoding="ascii")
        os.replace(tmp, path)
    except OSError as e:
        print(f"price guard: state not saved ({type(e).__name__})", file=sys.stderr)
        return False
    return True


def price_conflicts(results: list[dict], previous: dict, instruments: list[dict],
                    state: dict, now: float, accepted: set | None = None) -> dict[str, set[str]]:
    rows = {s["source"]: {r["code"]: r for r in s["rates"]} for s in results}
    drops = {}
    for ins in instruments:
        code = ins["code"]
        published = _level(previous.get(code))
        if published is not None and ins.get("bonbast_key") and ins["quote"] == "toman" and not ins.get("computed"):
            state.setdefault(code, {}).setdefault("confirmed", published)
        levels = {n: _level(rows[n][code]) for n in (LIVE_NAME, PRIMARY_NAME) if code in rows.get(n, {})}
        if not levels or None in levels.values():
            continue
        entry = state.get(code, {})
        confirmed, last = entry.get("confirmed"), published
        if last is None and len(levels) == 1:
            last = entry.get("last")
        hold = entry.pop("hold", None)
        if len(levels) == 2 and not _wild(*levels.values()):
            if abs(levels[LIVE_NAME] - levels[PRIMARY_NAME]) <= REPLACE_PCT * levels[PRIMARY_NAME]:
                state.setdefault(code, {})["confirmed"] = levels[PRIMARY_NAME]
            continue
        if len(levels) == 1:
            (value,) = levels.values()
            if last is None or any(ref is not None and not _wild(value, ref) for ref in (last, confirmed)):
                continue
            steady = hold is not None and now - hold[2] <= HOLD_GAP_SECONDS \
                and abs(value - hold[0]) <= REPLACE_PCT * hold[0]
            since = hold[1] if steady else now
            state.setdefault(code, {})["hold"] = [value, since, now]
            if now - since >= HOLD_SECONDS:
                if accepted is not None:
                    accepted.add(code)
                continue
        for ref in (confirmed, last):
            near = {} if ref is None else {n: v for n, v in levels.items() if not _wild(v, ref)}
            if near:
                break
        keep = min(near, key=lambda n: max(near[n], ref) / min(near[n], ref)) if near else None
        drops[code] = set(levels) - {keep}
    return drops


def shared_sells(live: dict, primary: dict) -> dict[str, tuple[dict, dict]]:
    mine = {r["code"]: r for r in primary["rates"]}
    return {r["code"]: (r, mine[r["code"]]) for r in live["rates"]
            if _shared_usable(r) and _shared_usable(mine.get(r["code"]))}


def price_holds(results: list[dict], state: dict, now: float) -> set[str]:
    pair = {s["source"]: s for s in results}
    if LIVE_NAME not in pair or PRIMARY_NAME not in pair:
        return set()
    held = set()
    for code, rows in shared_sells(pair[LIVE_NAME], pair[PRIMARY_NAME]).items():
        live, primary = map(_sell_of, rows)
        entry = state.get(code, {})
        ref = entry.get("confirmed")
        if ref is None or _wild(live, primary):
            continue
        if abs(live - primary) <= REPLACE_PCT * primary:
            entry.pop("split", None)
            continue
        live_nearer = max(live, ref) / min(live, ref) < max(primary, ref) / min(primary, ref)
        since, _ = entry.pop("split", (now, now))
        if live_nearer or since < now:
            entry["split"] = [since, now]
        if live_nearer and now - since < HOLD_SECONDS:
            held.add(code)
    return held


def hold_can_end(now: float) -> bool:
    return cadence.in_day_window(now) and cadence.in_day_window(now + HOLD_SECONDS)


def equal_line(live: dict, primary: dict) -> str:
    pairs = [(a, b) for a, b in shared_sells(live, primary).values() if a["kind"] == "currency"]
    equal = sum((a["buy"], a["sell"]) == (b["buy"], b["sell"]) for a, b in pairs)
    return f"inputs: {equal} of {len(pairs)} shared currencies equal"


def note_carried(state: dict, codes: list[str], now: float) -> int:
    crossed = 0
    for code in codes:
        entry = state.setdefault(code, {})
        total, seen = entry.get("carried", (0, now))
        grown = total + (now - seen if now - seen <= HOLD_GAP_SECONDS else 0)
        entry["carried"] = [grown, now]
        crossed += total <= STALE_CARRY_SECONDS < grown
    return crossed


def check_divergence(live: dict, primary: dict, skip=frozenset()) -> tuple[dict | None, int]:
    mine = {r["code"]: r for r in primary["rates"]}
    far, replace = 0, set()
    for r in live["rates"]:
        other = mine.get(r["code"])
        if r["code"] in skip or not (_shared_usable(r) and _shared_usable(other)):
            continue
        diff = abs(_sell_of(r) - _sell_of(other)) / _sell_of(other)
        if diff >= DIVERGE_PCT:
            far += 1
        if diff > REPLACE_PCT:
            replace.add(r["code"])
    if far >= DIVERGE_CODES:
        return None, 0
    if not replace:
        return live, 0
    trimmed = dict(live, rates=[r for r in live["rates"] if r["code"] not in replace])
    if "observed" in live:
        trimmed["observed"] = {c: v for c, v in live["observed"].items() if c not in replace}
    return trimmed, len(replace)


def count_apart(live: dict, primary: dict) -> int:
    mine = {r["code"]: r for r in primary["rates"]}
    far = 0
    for r in live["rates"]:
        other = mine.get(r["code"])
        if _shared_usable(r) and _shared_usable(other) \
                and abs(_sell_of(r) - _sell_of(other)) / _sell_of(other) >= DIVERGE_PCT:
            far += 1
    return far


def core_fingerprint(primary: dict, instruments: list[dict]) -> str:
    core = {i["code"] for i in instruments if i.get("bonbast_key") and not i.get("computed")}
    return rates_fingerprint([r for r in primary["rates"] if r["code"] in core])


def apply_live_first_guards(results: list[dict], now: float,
                            instruments: list[dict] | None = None, skip=frozenset()) -> tuple[list[dict], int]:
    global _LIVE_STATE
    live = next((s for s in results if s["source"] == LIVE_NAME), None)
    primary = next((s for s in results if s["source"] == PRIMARY_NAME), None)
    if live is None or primary is None:
        return results, 0
    checked, replaced = check_divergence(live, primary, skip)
    if checked is None:
        _note_block("diverge", None, now)
        _LIVE_RUN.update(outcome="blocked", kind="diverge")
        return [s for s in results if s is not live], 0
    frozen, _LIVE_STATE = live_guard.frozen_check(
        _LIVE_STATE, rates_fingerprint(live["rates"]),
        core_fingerprint(primary, instruments if instruments is not None else load_instruments()), now)
    if frozen:
        _note_block("frozen", None, now)
        _LIVE_RUN.update(outcome="blocked", kind="frozen")
        return [s for s in results if s is not live], 0
    if replaced:
        print(f"live: {replaced} row{'s' if replaced != 1 else ''} replaced", file=sys.stderr)
    return [checked if s is live else s for s in results], replaced


def rates_fingerprint(rates: list[dict]) -> str:
    values = {r["code"]: [r.get("buy"), r.get("sell"), r.get("price")] for r in rates}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]


def _row_hash(r: dict) -> str:
    return hashlib.sha256(json.dumps([r.get("buy"), r.get("sell"), r.get("price")]).encode()).hexdigest()[:12]


def changed_rows_line(previous, rates: list[dict], instruments: list[dict]) -> str:
    prev = previous.get("rates") if isinstance(previous, dict) else None
    if not isinstance(prev, list) or not prev:
        return "Changed rows: n/a (first run)"
    before = {r.get("code"): _row_hash(r) for r in prev if isinstance(r, dict)}
    kinds = {i["code"]: i["kind"] for i in instruments}
    counts = {k: 0 for k in dict.fromkeys(kinds.values())}
    for r in rates:
        if before.get(r["code"]) != _row_hash(r):
            k = kinds.get(r["code"], "other")
            counts[k] = counts.get(k, 0) + 1
    return "Changed rows: " + ", ".join(f"{k} {n}" for k, n in counts.items()) + f" (of {len(rates)})"


POUND_FILE = "pound_rate.json"
POUND_SECONDS = 6 * 3600
POUND_MAX_AGE = 7 * 86400
POUND_RANGE = (80, 260)
POUND_DEADLINE = 8


def parse_converter_table(obj) -> dict | None:
    if not isinstance(obj, dict):
        return None
    table: dict[str, float] = {}
    for k, v in obj.items():
        try:
            table[str(k).upper()] = float(v)
        except (TypeError, ValueError):
            continue
    return table


def fetch_converter(session: requests.Session) -> dict | None:
    h = headers()
    h["x-requested-with"] = "XMLHttpRequest"
    h["accept"] = "application/json, text/javascript, */*; q=0.01"
    try:
        r = session.post(f"{BASE}/converter", headers=h, timeout=20)
        _classify(r)
        raw = r.json()
    except SourceBlocked as e:
        _note_block(e.kind, e.retry_after)
        print("converter: blocked", file=sys.stderr)
        return None
    except (requests.RequestException, ValueError, SourceError) as e:
        print(f"converter: {type(e).__name__}", file=sys.stderr)
        return None
    table = parse_converter_table(raw)
    if table is None:
        print("converter: /converter did not return a JSON object", file=sys.stderr)
        return None
    return table


def compute_cross_rates(table: dict, eur_buy, eur_sell, instruments: list[dict]) -> list[dict]:
    if eur_buy is None or eur_sell is None:
        return []
    if table.get("EUR") != 1.0:
        print('converter: pivot check failed (EUR != 1.0); dropping computed rows', file=sys.stderr)
        return []
    pivot = table["EUR"]
    rates = []
    for ins in instruments:
        if not ins.get("computed"):
            continue
        rate = table.get(ins["bonbast_key"])
        if rate is None or not math.isfinite(rate) or rate <= 0:
            continue
        k = pivot / rate
        buy_raw = ins["unit"] * eur_buy * k
        sell_raw = ins["unit"] * eur_sell * k
        if not (math.isfinite(buy_raw) and math.isfinite(sell_raw)):
            continue
        rates.append({
            "code": ins["code"], "kind": ins["kind"], "unit": ins["unit"], "quote": ins["quote"],
            "buy": round(buy_raw), "sell": round(sell_raw), "price": None,
            "en": ins["en"], "fa": ins["fa"], "flag": ins["flag"], "computed": True,
            "buyRaw": buy_raw, "sellRaw": sell_raw,
        })
    return rates


def bonbast_eur_row(results: list[dict]) -> dict | None:
    for snap in results:
        if snap.get("source") != LIVE_NAME:
            continue
        row = next((r for r in snap.get("rates", []) if r.get("code") == "eur"), None)
        if _shared_usable(row):
            return row
    return None


def cross_rate_pivot(session: requests.Session, results: list[dict], instruments: list[dict],
                     now: float, fetch=fetch_source) -> dict | None:
    row = bonbast_eur_row(results)
    if row is not None:
        return row
    allowed = live_guard.effective_order([LIVE_NAME], LIVE_NAME, _LIVE_STATE, now, False)
    if LIVE_NAME not in allowed:
        return None
    return bonbast_eur_row(collect_sources(session, instruments, [LIVE_NAME], fetch=fetch))


def read_pound(path: Path) -> tuple[float, str, float]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return float(saved["tried"]), str(saved["day"]), float(saved["rate"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0, "", 0.0


def refresh_pound_rate(session, state_dir, now: float) -> None:
    if not state_dir:
        return
    path = Path(state_dir) / POUND_FILE
    tried, day, rate = read_pound(path)
    if 0 <= now - tried < POUND_SECONDS:
        return

    def save():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps({"tried": now, "day": day, "rate": rate}).encode("utf-8"))

    def request():
        r = session.get(endpoints.POUND_RATE, timeout=5)
        r.raise_for_status()
        return r.json()[0]

    try:
        save()
        row = gheymat_news.call_bounded(request, POUND_DEADLINE)
        if row["base"] == "EUR" and row["quote"] == "SYP" and POUND_RANGE[0] <= float(row["rate"]) <= POUND_RANGE[1]:
            day, rate = date.fromisoformat(row["date"]).isoformat(), float(row["rate"])
            save()
    except Exception as e:
        print(f"pound rate: {type(e).__name__}", file=sys.stderr)


def pound_rate(state_dir, now: float) -> float | None:
    if not state_dir:
        return None
    _, day, rate = read_pound(Path(state_dir) / POUND_FILE)
    fresh = day >= datetime.fromtimestamp(now - POUND_MAX_AGE, timezone.utc).date().isoformat()
    return rate if fresh and POUND_RANGE[0] <= rate <= POUND_RANGE[1] else None


def fetch_computed_rates(session: requests.Session, direct_rates: list[dict], instruments: list[dict],
                          fetcher=None) -> list[dict]:
    eur = next((r for r in direct_rates if r["code"] == "eur"), None)
    if eur is None or eur["buy"] is None or eur["sell"] is None:
        return []
    table = (fetcher or fetch_converter)(session)
    if table is None:
        return []
    table["SYP"] = pound_rate(os.environ.get("GHEYMAT_STATE_DIR"), time.time())
    return compute_cross_rates(table, eur["buy"], eur["sell"], instruments)


def merge_rates(direct_rates: list[dict], computed_rates: list[dict], instruments: list[dict]) -> list[dict]:
    if not computed_rates:
        return direct_rates
    by_code = {r["code"]: r for r in direct_rates + computed_rates}
    return [by_code[i["code"]] for i in instruments if i["code"] in by_code]


ARCHIVE_START = "2012-10-09"
COIN_NAMES = {"azadi": "azadi", "emami": "emami", "\u00bd azadi": "half", "\u00bc azadi": "quarter", "gerami": "gerami"}
BLOCK_RUN = 4


def _cells(fragment: str) -> list[str]:
    import html as _html
    return [_html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<td.*?</td>", fragment, flags=re.S)]


def parse_archive(page: str) -> tuple[str | None, dict[str, tuple[int | None, int | None]]]:
    shown = re.search(r"\d{4}-\d{2}-\d{2}", page)
    values: dict[str, tuple[int | None, int | None]] = {}
    for table in re.findall(r"<table.*?</table>", page, flags=re.S):
        rows = [_cells(tr) for tr in re.findall(r"<tr.*?</tr>", table, flags=re.S)]
        rows = [r for r in rows if r]
        if not rows:
            continue
        header = [c.lower() for c in rows[0]]
        if header[:1] == ["code"]:
            for r in rows[1:]:
                if len(r) >= 4:
                    values[r[0].lower()] = (to_int(r[3]), to_int(r[2]))
        elif header[:1] == ["gold coins"]:
            for r in rows[1:]:
                if len(r) >= 3:
                    code = COIN_NAMES.get(r[0].lower())
                    if code:
                        values[code] = (to_int(r[2]), to_int(r[1]))
    return (shown.group(0) if shown else None), values


def fetch_archive(session: requests.Session, date: str) -> tuple[str | None, dict]:
    r = session.post(f"{BASE}/archive", headers=headers(), cookies=COOKIES, timeout=30, data={"date": date})
    r.raise_for_status()
    if "/cdn-cgi/challenge-platform" in r.text and "<table" not in r.text:
        raise SystemExit("bonbast: challenge page on /archive")
    return parse_archive(r.text)


ARCHIVE_GUARD_DAYS = 1000


def load_daily(out: Path) -> dict:
    daily = load_published(out, "v1/daily.json", SEALER)
    if isinstance(daily, dict) and isinstance(daily.get("codes"), dict) and isinstance(daily.get("start"), str):
        return daily
    return {"start": ARCHIVE_START, "codes": {}}


def archive_shrank(out: Path, daily: dict) -> tuple[int, int] | None:
    previous = load_published(out, "health", SEALER)
    before = previous.get("archiveDays") if isinstance(previous, dict) else None
    if isinstance(before, bool) or not isinstance(before, int) or before < ARCHIVE_GUARD_DAYS:
        return None
    now = len(known_dates(daily))
    return (before, now) if now < before // 2 else None


def live_prices_for(rates: list[dict], daily: dict) -> dict:
    prices = {}
    try:
        codes = daily["codes"]
        rows = list(rates)
    except Exception:
        return {}
    for r in rows:
        try:
            if r.get("code") in codes and r.get("kind") in ("currency", "coin"):
                price = r.get("sell") if r.get("sell") is not None else r.get("buy")
                if isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
                    prices[r["code"]] = float(price)
        except Exception:
            continue
    return prices


def crypto_prices_for(rates: list[dict]) -> dict:
    prices = {}
    for r in rates:
        if r.get("kind") != "crypto":
            continue
        price = r.get("price")
        if isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            prices[r["code"]] = float(price)
    return prices


def save_daily(out: Path, daily: dict) -> None:
    write(out / "v1" / "daily.json", daily)


def known_dates(daily: dict) -> set[str]:
    dates: set[str] = set()
    for series in daily["codes"].values():
        dates.update(series.keys())
    return dates


def merge_day(daily: dict, date: str, values: dict[str, tuple[int | None, int | None]]) -> None:
    for code, (buy, sell) in values.items():
        if buy is None and sell is None:
            continue
        daily["codes"].setdefault(code, {})[date] = [buy, sell]


def fill_days(session: requests.Session, daily: dict, dates: list[str], pace: float, fetcher=None) -> int:
    fetcher = fetcher or (lambda d: fetch_archive(session, d))
    fetched = 0
    previous = None
    identical_run = 0
    pending: list[tuple[str, dict]] = []
    for day in dates:
        try:
            shown, values = fetcher(day)
        except (requests.RequestException, SystemExit) as e:
            print(f"archive {day}: {type(e).__name__}", file=sys.stderr)
            break
        if shown != day or len(values) < 20:
            print(f"archive {day}: page shows {shown}, {len(values)} values; stopping", file=sys.stderr)
            break
        if previous is not None and values == previous:
            identical_run += 1
        else:
            identical_run = 0
        previous = values
        pending.append((day, values))
        if identical_run >= BLOCK_RUN:
            print(f"archive: {BLOCK_RUN + 1} identical payloads ending {day}; suspected soft-block, discarding them", file=sys.stderr)
            pending = pending[: -(BLOCK_RUN + 1)]
            break
        time.sleep(max(0.0, pace + random.uniform(-0.4, 0.6)))
    for day, values in pending:
        merge_day(daily, day, values)
        fetched += 1
    return fetched


def recent_missing_dates(daily: dict, days: int) -> list[str]:
    have = known_dates(daily)
    today = datetime.now(timezone.utc).date()
    out = []
    for i in range(1, days + 1):
        d = (today - timedelta(days=i)).isoformat()
        if d not in have:
            out.append(d)
    return out


def backfill_dates(daily: dict, count: int) -> list[str]:
    have = known_dates(daily)
    today = datetime.now(timezone.utc).date()
    earliest = min(have) if have else today.isoformat()
    cursor = datetime.strptime(earliest, "%Y-%m-%d").date() - timedelta(days=1)
    floor = datetime.strptime(daily.get("start", ARCHIVE_START), "%Y-%m-%d").date()
    out = []
    while len(out) < count and cursor >= floor:
        d = cursor.isoformat()
        if d not in have:
            out.append(d)
        cursor -= timedelta(days=1)
    return out


def write_history_files(out: Path, daily: dict) -> int:
    written = 0
    for code, series in daily["codes"].items():
        points = []
        for day in sorted(series):
            buy, sell = series[day]
            price = sell if sell is not None else buy
            if _price(price):
                points.append({"date": day, "price": float(price), "buy": buy, "sell": sell})
        if points:
            write(out / "v1" / "history" / code, {"code": code, "days": len(points), "points": points})
            written += 1
    return written


def write_long_history(out: Path, archive_file: Path, units: dict[str, int] | None = None) -> int:
    if not archive_file.exists():
        return 0
    try:
        data = json.loads(archive_file.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return 0
    units = units or {}
    rebuild = rebuild_long_history.enabled()
    dollar = rebuild_long_history.dollar_points(data) if rebuild else {}
    world = rebuild_long_history.load_world(archive_file.with_name("world_rates.json")) if rebuild else {}
    copied = {p["ts"][:10]: p.get("sp") or p.get("bp")
              for item in data if item.get("ab") == "usd" for p in item.get("ps", []) if p.get("ts")}
    written = 0
    for item in data:
        code = item.get("ab")
        unit = units.get(code, 1)
        total = 0
        if rebuild and code:
            pts = rebuild_long_history.observed_points(item, dollar, unit)
            total = len(pts)
        else:
            pts = []
            for p in item.get("ps", []):
                price = p.get("sp") or p.get("bp")
                if code and price and p.get("ts"):
                    total += 1
                    day = p["ts"][:10]
                    if code != "usd" and day < "2018-01-01" and copied.get(day) == price:
                        continue
                    pts.append({"date": day, "price": float(price) * unit})
            pts.sort(key=lambda x: x["date"])
        if total >= 10:
            doc = {"code": code, "days": len(pts), "points": pts, "source": "coarse-archive"}
            if rebuild:
                derived = rebuild_long_history.derived_points(code, unit, dollar, world, {p["date"] for p in pts})
                doc |= {"derived": derived, "gaps": rebuild_long_history.gaps(code, pts + derived)}
            write(out / "v1" / "longhistory" / code, doc)
            written += 1
    return written


PRIVACY_HTML = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Gheymat Privacy Policy</title>
<style>body{font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 20px;color:#111}
h1{font-size:28px}h2{font-size:18px;margin-top:28px}p,li{color:#333}footer{margin-top:48px;color:#777;font-size:13px}</style>
<h1>Gheymat Privacy Policy</h1>
<p>Last updated: 2026-11-08</p>
<p>Gheymat is an app for iPhone, Apple Watch and Android that shows Iranian free-market currency, gold and crypto
prices. This policy covers the Gheymat app on every platform, including its widgets.</p>
<h2>Data we collect</h2>
<p><strong>None.</strong> Gheymat has no user accounts, no sign-in, no analytics SDK, no advertising SDK, and no
crash-reporting SDK. The app does not know who you are and cannot identify you.</p>
<h2>Data stored on your device</h2>
<p>Your favourites, your chosen list/grid layout, your appearance and price-unit settings, your price alerts, and a
local cache of the latest prices are stored only in the app's local storage on your device. Home-screen widgets and
the Apple Watch app read the same on-device data. This data never leaves your device and is not visible to us.</p>
<h2>Notifications and permissions</h2>
<p>Price alerts are checked on your device and shown as local notifications; your alerts are never sent anywhere.
On Android the app asks for the notifications permission only when you create your first alert, and uses internet
access only to fetch prices.</p>
<h2>Network requests</h2>
<p>The app fetches currency, gold and crypto prices from Gheymat's own data feed. These requests carry no
account identifier, advertising identifier, or other data that identifies you. Standard network metadata (such
as your IP address) is visible to the hosting infrastructure the way it is for any web request, and is not
logged or retained by us in a way that is linked to you.</p>
<h2>Price data source</h2>
<p>Prices come from public Iranian market data. Gheymat is an independent app and is not affiliated with, endorsed
by, or operated by any market or exchange.</p>
<h2>Children</h2>
<p>Gheymat is not directed at children and does not knowingly collect data from anyone, including children,
because it does not collect data from anyone.</p>
<h2>Changes</h2>
<p>If this policy changes, the date above will change. Material changes will be reflected in the app's release
notes.</p>
<h2>Contact</h2>
<p>Questions about this policy: <a href="mailto:mohsen.rezaniaa75@gmail.com">mohsen.rezaniaa75@gmail.com</a></p>
<footer><a href="support.html">Support</a></footer>
"""

SUPPORT_HTML = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Gheymat Support</title>
<style>body{font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 20px;color:#111}
h1{font-size:28px}h2{font-size:18px;margin-top:28px}p,li{color:#333}footer{margin-top:48px;color:#777;font-size:13px}</style>
<h1>Gheymat Support</h1>
<h2>Contact</h2>
<p>For help, feedback or bug reports: <a href="mailto:mohsen.rezaniaa75@gmail.com">mohsen.rezaniaa75@gmail.com</a></p>
<h2>Prices look stale or wrong</h2>
<p>Gheymat shows a freshness indicator at the top of the Prices screen. The upstream market data updates on its
own schedule and is not always live by the second; the app shows exactly when it last updated. If it has been
stuck for a long time, pull down on the Prices screen to refresh, or check your internet connection.</p>
<h2>Is this financial advice?</h2>
<p>No. Gheymat shows market prices and a simple trend line computed from recent history. Nothing in the app is
financial advice, and the trend estimate is not a prediction you should rely on for financial decisions.</p>
<h2>Why can't I see 40 years of history for gold or coins?</h2>
<p>Daily history going back to 2018 is available for currencies. Gold, coins and crypto currently only have the
history the app itself has collected since you started using it; older daily history for those is on our
roadmap.</p>
<footer><a href="privacy.html">Privacy Policy</a></footer>
"""

INTRADAY_DAYS = 7
INTRADAY_REPAIRS = HERE / "intraday_repairs.json"


def _level(point) -> float | None:
    if not isinstance(point, dict):
        return None
    v = point.get("sell") or point.get("price") or point.get("buy")
    return float(v) if isinstance(v, (int, float)) and 0 < v < math.inf else None


def _utc_stamp(value) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{value!r} is not an ISO timestamp")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_repairs(path: Path | None = None) -> list[dict]:
    path = path or INTRADAY_REPAIRS
    try:
        if not path.exists():
            return []
        entries = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError("not a JSON list")
        repairs = []
        for entry in entries:
            codes, factor = entry["codes"], entry.get("belowFactor")
            if not isinstance(codes, list) or not all(isinstance(c, str) for c in codes):
                raise ValueError("codes must be a list of strings")
            if factor is not None and (isinstance(factor, bool) or not isinstance(factor, (int, float))
                                       or not factor > 0):
                raise ValueError("belowFactor must be a positive number")
            repairs.append({"codes": set(codes), "from": _utc_stamp(entry["from"]), "to": _utc_stamp(entry["to"]),
                            "belowFactor": factor})
        return repairs
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as e:
        print(f"intraday repairs: {path.name} ignored ({type(e).__name__}: {e})", file=sys.stderr)
        return []


def drop_repaired_points(code: str, points: list, reference: float | None, repairs: list[dict]) -> list:
    if not repairs:
        return points

    def repaired(p) -> bool:
        if not isinstance(p, dict):
            return False
        ts, level = str(p.get("ts", "")), _level(p)
        for e in repairs:
            if code not in e["codes"] or not e["from"] <= ts < e["to"]:
                continue
            if e["belowFactor"] is None:
                return True
            if level is not None and reference is not None and level * e["belowFactor"] < reference:
                return True
        return False
    return [p for p in points if not repaired(p)]


INTRADAY_MIN_GAP = 150


def _gap_seconds(newer: str, older) -> float | None:
    try:
        a = datetime.strptime(newer, "%Y-%m-%dT%H:%M:%SZ")
        b = datetime.strptime(str(older), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return (a - b).total_seconds()


def append_intraday(out: Path, snapshot: dict, observed: dict[str, str] | None = None,
                    live_stamp: str | None = None) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=INTRADAY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    repairs = [e for e in load_repairs() if e["to"] > cutoff]
    observed = observed or {}
    written = 0
    for r in snapshot["rates"]:
        if r.get("computed"):
            continue
        path = out / "v1" / "intraday" / r["code"]
        previous = load_published(out, f"v1/intraday/{r['code']}", SEALER)
        points = previous.get("points", []) if isinstance(previous, dict) else []
        if not isinstance(points, list):
            points = []
        sample = {"ts": observed.get(r["code"], snapshot["fetchedAt"]),
                  "buy": r["buy"], "sell": r["sell"], "price": r["price"]}
        kept = drop_repaired_points(r["code"], points, _level(sample), repairs)
        repaired, points = len(kept) != len(points), kept
        fresh = not points or str(points[-1].get("ts", "")) < sample["ts"]
        if fresh and points and live_stamp is not None and sample["ts"] == live_stamp:
            gap = _gap_seconds(sample["ts"], points[-1].get("ts", ""))
            fresh = gap is None or gap >= INTRADAY_MIN_GAP
        if not fresh and not repaired:
            continue
        points = [p for p in points if isinstance(p, dict) and p.get("ts", "") >= cutoff]
        if fresh:
            points.append(sample)
        write(path, {"code": r["code"], "days": INTRADAY_DAYS, "points": points})
        written += 1
    return written


SEALER = None
NEWS_ICON_SECONDS = 30
NEWS_SUMMARY_SECONDS = 35
PLAIN_ALSO = True


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write(path: Path, obj) -> None:
    try:
        _write_document(path, obj)
    except ValueError as e:
        if path.name == "latest":
            raise
        print(f"document skipped ({type(e).__name__})", file=sys.stderr)


def _write_document(path: Path, obj) -> None:
    plain = envelope = None
    if PLAIN_ALSO or SEALER is None:
        plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if SEALER is not None:
        root = _dist_root(path)
        logical = path.relative_to(root).as_posix()
        sealed = root / SEALER.opaque_path(logical)
        envelope = json.dumps(SEALER.seal(logical, obj), separators=(",", ":"))
    if plain is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, plain)
    elif path.exists():
        path.unlink()
    if envelope is not None:
        sealed.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(sealed, envelope)


_DIST_ROOT: Path | None = None


def _dist_root(path: Path) -> Path:
    if _DIST_ROOT is not None:
        return _DIST_ROOT
    for parent in path.parents:
        if parent.name == "v1":
            return parent.parent
    return path.parent


def enrich_news(out: Path, result, deadline: float) -> None:
    if not result or result.get("skipped"):
        return
    state_dir = os.environ.get("GHEYMAT_STATE_DIR")

    def read_top():
        doc = load_published(out, gheymat_news.LOGICAL, SEALER) or {}
        by_id = {i["id"]: i for i in doc.get("items", [])}
        return doc, [by_id[i] for i in result["top"] if i in by_id]

    if deadline - time.monotonic() > NEWS_ICON_SECONDS:
        try:
            doc, top = read_top()
            cache = news_icons.refresh(state_dir, [i["url"] for i in top], datetime.now(timezone.utc))
            if doc.get("items"):
                write(out / gheymat_news.LOGICAL, gheymat_news.with_icons(doc, cache))
        except Exception as e:
            print(f"news: icons skipped ({type(e).__name__})")
    if deadline - time.monotonic() > NEWS_SUMMARY_SECONDS:
        try:
            news_summary.update(state_dir, read_top()[1], datetime.now(timezone.utc), os.environ)
        except Exception as e:
            print(f"news: summary skipped ({type(e).__name__})")


def news_only(out: Path) -> int:
    global SEALER, PLAIN_ALSO, _DIST_ROOT
    _DIST_ROOT = out
    SEALER = Sealer.from_env()
    PLAIN_ALSO = os.environ.get("GHEYMAT_PLAIN", "1") == "1"
    if SEALER is None:
        print("news: no sealing keys; nothing to refresh", file=sys.stderr)
        return 4
    deadline = time.monotonic() + float(os.environ.get("GHEYMAT_NEWS_SECONDS") or 150)
    before = gheymat_news.last_check(load_published(out, gheymat_news.LOGICAL, SEALER))
    try:
        result = gheymat_news.publish(lambda logical, obj: write(out / logical, obj),
                                      lambda logical: load_published(out, logical, SEALER), archive_root=out)
        enrich_news(out, result, deadline)
        after = gheymat_news.last_check(load_published(out, gheymat_news.LOGICAL, SEALER))
    except Exception as e:
        print(f"news: refresh failed ({type(e).__name__})", file=sys.stderr)
        return 5
    print("news: refreshed" if after is not None and (before is None or after > before) else "news: unchanged")
    return 0


def notify(out: Path) -> int:
    global SEALER
    SEALER = Sealer.from_env()
    state_dir = os.environ.get("GHEYMAT_STATE_DIR") or None
    snapshot = load_published(out, "v1/latest", SEALER)
    try:
        import live_notify
        live_notify.run(os.environ, state_dir, snapshot["rates"], load_daily(out),
                        gheymat_ai.default_today().isoformat(), snapshot["fetchedAt"],
                        load_doc=lambda logical: load_published(out, logical, SEALER))
    except Exception:
        pass
    try:
        import telegram_rates
        telegram_rates.run(os.environ, state_dir, snapshot["rates"], datetime.now(timezone.utc),
                           observed_at=snapshot["fetchedAt"])
    except Exception:
        pass
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    ap.add_argument("--history", action="store_true", help="fill missing recent days from the archive and rewrite v1/history/*")
    ap.add_argument("--backfill", type=int, default=0, help="also fetch N older archive days (chunked backfill to 2012-10-09)")
    ap.add_argument("--pace", type=float, default=2.5, help="seconds between archive requests")
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--ai", action="store_true", help="also publish the Pro AI documents (v1/ai/*); never blocks prices")
    ap.add_argument("--mark", action="store_true", help="print the primary source's newest observation time and exit")
    ap.add_argument("--defer-news", action="store_true", help="re-seal the published news without refreshing it")
    ap.add_argument("--news-only", action="store_true", help="refresh only the news document in --out and exit")
    ap.add_argument("--notify", action="store_true", help="send the messages for the documents already in --out and exit")
    args = ap.parse_args()
    if args.notify:
        return notify(Path(args.out))
    if args.mark:
        mark = hansha_mark(fetch_hansha(requests.Session()))
        if mark is None:
            return 1
        print(mark)
        return 0
    if args.news_only:
        return news_only(Path(args.out))
    global _LIVE_STATE
    state_path = os.environ.get("GHEYMAT_LIVE_STATE")
    _LIVE_STATE = live_guard.load_state(state_path, time.time())
    try:
        return _publish(args)
    finally:
        live_guard.save_state(state_path, _LIVE_STATE)


def collect_planned(session, instruments: list[dict], now: float, quiet: bool) -> tuple[list[dict], bool]:
    live_first = live_first_active(now)
    _LIVE_RUN.update(outcome=None, kind=None)
    order = plan_sources(now, _LIVE_STATE)
    results = collect_sources(session, instruments, order)
    if quiet and LIVE_NAME not in order:
        probe, _, _ = combine_sources(results, instruments)
        if len(probe["rates"]) < MIN_DIRECT:
            wider = plan_sources(now, _LIVE_STATE, primary_short=True)
            extra = [n for n in wider if n not in order]
            if extra:
                results = results + collect_sources(session, instruments, extra)
                rank = {n: i for i, n in enumerate(wider)}
                results.sort(key=lambda s: rank.get(s["source"], len(rank)))
    return results, live_first


def _reader(out: Path):
    return lambda logical: load_published(out, logical, SEALER)


def _writer(out: Path):
    return lambda logical, obj: write(out / logical, obj)


def load_previous(out: Path) -> tuple[dict | None, dict]:
    previous, last_rows = None, {}
    try:
        previous = load_published(out, "v1/latest", SEALER)
        last_rows = {r["code"]: r for r in previous["rates"]}
    except Exception:
        pass
    return previous, last_rows


def open_guard(last_rows: dict) -> tuple[tuple[Path, tuple[bytes, ...]] | None, dict]:
    store, guard_state = load_guard_state()
    if not guard_state:
        guard_state = {c: {"last": _level(r)} for c, r in last_rows.items() if _level(r) is not None}
    return store, guard_state


def guard_results(results: list[dict], last_rows: dict, instruments: list[dict], store, guard_state: dict,
                  now: float, live_first: bool, accepted: set[str]) -> tuple[list[dict], dict, set[str]]:
    conflicts = price_conflicts(results, last_rows, instruments, guard_state, now, accepted)
    held_live = price_holds(results, guard_state, now)
    if not hold_can_end(now):
        held_live = set()
    if not save_guard_state(store, guard_state):
        held_live = set()
    live_kept = {c for c, dropped in conflicts.items() if LIVE_NAME not in dropped}
    pair = {x["source"]: x for x in results}
    both = LIVE_NAME in pair and PRIMARY_NAME in pair
    if both:
        print(equal_line(pair[LIVE_NAME], pair[PRIMARY_NAME]), file=sys.stderr)
        if check_divergence(pair[LIVE_NAME], pair[PRIMARY_NAME], live_kept)[0] is None:
            held_live = set()
    if live_first:
        results, _ = apply_live_first_guards(results, now, instruments, live_kept | held_live)
    elif both:
        print(f"live: {count_apart(pair[LIVE_NAME], pair[PRIMARY_NAME])} codes "
              f"{round(DIVERGE_PCT * 100)}% apart", file=sys.stderr)
    return results, conflicts, held_live


def report_live(live_snap: dict | None, quiet: bool) -> None:
    if live_snap is not None:
        _note_clean()
        print(live_guard.status_line("ok", fp=rates_fingerprint(live_snap["rates"])))
    elif _LIVE_RUN["outcome"] is not None:
        print(live_guard.status_line(_LIVE_RUN["outcome"], _LIVE_RUN["kind"]))
    elif quiet:
        print(live_guard.status_line("quiet"))


def drop_conflicts(results: list[dict], conflicts: dict) -> list[dict]:
    if not conflicts:
        return results
    print(f"price guard: {len(conflicts)} codes", file=sys.stderr)
    return [dict(s, rates=[r for r in s["rates"] if s["source"] not in conflicts.get(r["code"], ())])
            for s in results]


def carry_over(snapshot: dict, previous: dict | None, last_rows: dict, conflicts: dict,
               instruments: list[dict]) -> list[dict]:
    present = {r["code"] for r in snapshot["rates"]}
    carried = [last_rows[c] for c in conflicts if c not in present and _level(last_rows.get(c)) is not None]
    snapshot["rates"] = merge_rates(snapshot["rates"], carried, instruments)
    if carried and snapshot["source"] == "none":
        snapshot["source"] = previous["source"]
    return carried


def compute_rates(session: requests.Session, results: list[dict], snapshot: dict, conflicts: dict,
                  instruments: list[dict], quiet: bool) -> list[dict]:
    try:
        pivot_row = None
        if not quiet and "eur" not in conflicts:
            pivot_row = cross_rate_pivot(session, results, instruments, time.time())
        if not quiet and pivot_row is None:
            pivot_row = next((r for r in snapshot["rates"] if r["code"] == "eur"), None)
        return [] if pivot_row is None else fetch_computed_rates(session, [pivot_row], instruments)
    except (ValueError, OverflowError, ArithmeticError) as e:
        print(f"converter: unexpected error computing cross-rates: {e}", file=sys.stderr)
        return []


def guard_computed(computed_rates: list[dict], passed: list[dict], carried: list[dict], last_rows: dict,
                   instruments: list[dict], store, guard_state: dict, now: float, accepted: set[str]) -> list[dict]:
    held = price_conflicts([{"source": PRIMARY_NAME, "rates": computed_rates}], last_rows, instruments,
                           guard_state, now, accepted)
    held_rows = [last_rows[c] for c in held if _level(last_rows.get(c)) is not None]
    computed_rates = [r for r in computed_rates if r["code"] not in held]
    for r in passed + computed_rates:
        if _level(r) is not None:
            entry = guard_state.setdefault(r["code"], {})
            entry["last"] = _level(r)
            entry.pop("carried", None)
    carried.extend(held_rows)
    stale = note_carried(guard_state, [r["code"] for r in carried], now)
    save_guard_state(store, guard_state)
    if accepted:
        print(f"::warning::price guard: {len(accepted)} held values accepted")
    if stale:
        print(f"::warning::price guard: {stale} codes carried over {STALE_CARRY_SECONDS // 60} minutes")
    return computed_rates + held_rows


def add_tickers(session: requests.Session, snapshot: dict, computed_rates: list[dict], conflicts: dict,
                instruments: list[dict]) -> tuple[dict, tuple[dict, dict]]:
    ticker_stats = ({}, {})
    usd_prices = usd_ticker.fetch(session, ticker_stats)
    taken = {r["code"] for r in snapshot["rates"]} | set(conflicts)
    snapshot["rates"] = merge_rates(snapshot["rates"], computed_rates + usd_ticker.new_rows(usd_prices, instruments, taken),
                                    instruments)
    usd_ticker.annotate(snapshot["rates"], usd_prices)
    return usd_prices, ticker_stats


def report_rows(previous: dict | None, snapshot: dict, direct_rates: list[dict], instruments: list[dict]) -> None:
    try:
        print(changed_rows_line(previous, snapshot["rates"], instruments))
    except Exception:
        print("Changed rows: n/a")
    try:
        print(rate_checks.line(previous, direct_rates, age_seconds(previous["fetchedAt"]) if previous else None))
    except Exception:
        print("rates check: n/a")


def write_crypto_markets(out: Path, session: requests.Session, snapshot: dict, usd_prices: dict,
                         ticker_stats: tuple[dict, dict]) -> None:
    usdt_toman = next((r.get("price") for r in snapshot["rates"] if r["code"] == "usdt" and r["quote"] == "toman"), None)
    try:
        markets = crypto_markets.build(usd_prices, ticker_stats, usdt_toman, utc_now_iso())
    except (ValueError, OverflowError, ArithmeticError) as e:
        print(f"markets: skipped: {type(e).__name__}")
        markets = None
    if markets:
        try:
            markets = crypto_markets.with_caps(markets, os.environ.get("GHEYMAT_STATE_DIR"), session,
                                               os.environ.get("MARKET_CAPS_KEY", ""), time.time())
        except Exception as e:
            print(f"market-cap: skipped: {type(e).__name__}")
        write(out / crypto_markets.LOGICAL, markets)


def write_pages(out: Path) -> None:
    try:
        import gheymat_messages
        gheymat_messages.publish(_writer(out))
    except Exception as e:
        print(f"messages: skipped: {type(e).__name__}")
    (out / "privacy.html").write_text(PRIVACY_HTML, encoding="utf-8")
    (out / "support.html").write_text(SUPPORT_HTML, encoding="utf-8")


def history_step(args, out: Path, session: requests.Session, daily: dict, instruments: list[dict],
                 usd_prices: dict, quiet: bool) -> None:
    dates = recent_missing_dates(daily, 7) if args.history else []
    if args.backfill and not quiet:
        dates += backfill_dates(daily, args.backfill)
    dates = [] if quiet else list(dict.fromkeys(dates))
    fetched = fill_days(session, daily, dates, args.pace)
    save_daily(out, daily)
    files = write_history_files(out, daily)
    long_files = write_long_history(out, HERE.parent / "archive" / "all.json",
                                    {i["code"]: i["unit"] for i in instruments})
    try:
        crypto_files = 0 if quiet else crypto_history.run(
            requests.Session(), instruments, daily, _reader(out), _writer(out),
            live=usd_prices, start=random.randrange(len(instruments)))
    except Exception as e:
        print(f"crypto history: skipped: {type(e).__name__}")
        crypto_files = 0
    have = known_dates(daily)
    print(f"history: {crypto_files} crypto files; fetched {fetched} archive days, {files} history files, {long_files} long-history files, "
          f"coverage {min(have) if have else '-'} .. {max(have) if have else '-'} ({len(have)} days)")


def ai_step(out: Path, daily: dict, sampled: dict, snapshot: dict, instruments: list[dict], refresh_news: bool) -> None:
    live_prices = live_prices_for(sampled["rates"], daily)
    gheymat_ai.run_step(daily, _writer(out), _reader(out),
                        signals_http=requests.Session(), archive_root=out,
                        refresh_news=refresh_news,
                        live_prices={**crypto_prices_for(snapshot["rates"]), **live_prices},
                        crypto_codes=[i["code"] for i in instruments if i["kind"] == "crypto"])
    if os.environ.get("GHEYMAT_STATE_DIR"):
        try:
            import live_close
            live_close.day_hook(os.environ, datetime.now(timezone.utc), live_prices, print)
        except Exception:
            pass


def markets_step(out: Path, state_dir: str | None) -> None:
    try:
        import gheymat_markets
        gheymat_markets.publish(_reader(out), _writer(out), state_dir)
    except Exception as e:
        print(f"markets: skipped: {type(e).__name__}")


def metals_step(out: Path, state_dir: str | None, sampled: dict, daily: dict) -> None:
    try:
        import metal_closes
        metal_closes.run(state_dir, sampled["rates"], datetime.now(timezone.utc), _reader(out), _writer(out),
                         known=set(daily["codes"]))
    except Exception:
        pass


def write_health(out: Path, snapshot: dict, counts: dict, fingerprint: str, daily: dict, computed: bool) -> None:
    write(out / "health", {
        "ok": True, "lastFetchAt": snapshot["fetchedAt"],
        "ageSeconds": round(max(0.0, age_seconds(snapshot["fetchedAt"])), 1), "consecutiveFailures": 0,
        "proxyPool": {"size": 0, "healthy": 0, "inUse": None, "enabled": False, "paidConfigured": False},
        "seq": snapshot["seq"], "source": snapshot["source"], "sources": counts, "mode": "static",
        "fingerprint": fingerprint,
        "archiveDays": len(known_dates(daily)),
        "converter": {"fetchedAt": utc_now_iso() if computed else None,
                      "ageSeconds": 0.0 if computed else None, "stale": not computed},
    })


def _open_output(out: Path) -> None:
    global SEALER, PLAIN_ALSO, _DIST_ROOT
    _DIST_ROOT = out
    SEALER = Sealer.from_env()
    PLAIN_ALSO = os.environ.get("GHEYMAT_PLAIN", "1") == "1"
    print("sealed channel:", "on" if SEALER else "off (no keys)", "| plain files:", "on" if PLAIN_ALSO or SEALER is None else "off")


def _publish(args) -> int:
    out = Path(args.out)
    _open_output(out)
    instruments = load_instruments()
    session = requests.Session()
    now = time.time()
    quiet = live_first_active(now) and live_guard.is_quiet(_LIVE_STATE, now)
    results, live_first = collect_planned(session, instruments, now, quiet)
    previous, last_rows = load_previous(out)
    store, guard_state = open_guard(last_rows)
    accepted: set[str] = set()
    results, conflicts, held_live = guard_results(results, last_rows, instruments, store, guard_state, now,
                                                  live_first, accepted)
    live_snap = next((s for s in results if s["source"] == LIVE_NAME), None)
    if live_snap is not None:
        conflicts.update({c: {PRIMARY_NAME} for c in held_live})
    report_live(live_snap, quiet)
    results = drop_conflicts(results, conflicts)
    snapshot, counts, observed = combine_sources(results, instruments, live_first=live_first)
    passed = list(snapshot["rates"])
    carried = carry_over(snapshot, previous, last_rows, conflicts, instruments)
    if len(snapshot["rates"]) < MIN_DIRECT:
        print(f"only {len(snapshot['rates'])} rates from all sources; refusing to publish", file=sys.stderr)
        return 2
    fingerprint = rates_fingerprint(snapshot["rates"])
    daily = load_daily(out)
    shrank = archive_shrank(out, daily)
    if shrank is not None:
        print(f"archive state shrank from {shrank[0]} to {shrank[1]} days; refusing to publish", file=sys.stderr)
        return 3
    computed_rates = compute_rates(session, results, snapshot, conflicts, instruments, quiet)
    computed_rates = guard_computed(computed_rates, passed, carried, last_rows, instruments, store, guard_state,
                                    now, accepted)
    direct_rates = snapshot["rates"]
    usd_prices, ticker_stats = add_tickers(session, snapshot, computed_rates, conflicts, instruments)
    report_rows(previous, snapshot, direct_rates, instruments)
    snapshot = finite(snapshot)
    write(out / "v1" / "latest", snapshot)
    write(out / "v1" / "instruments", instruments)
    write_crypto_markets(out, session, snapshot, usd_prices, ticker_stats)
    write_pages(out)
    print(f"latest: {len(snapshot['rates'])} rates ({' + '.join(str(v) for v in counts.values())} + {len(computed_rates)} computed), "
          f"observed {snapshot['fetchedAt']}, "
          f"fp {fingerprint}")
    sampled = dict(snapshot, rates=[r for r in snapshot["rates"] if r not in carried])
    print(f"intraday: {append_intraday(out, sampled, observed, live_snap["fetchedAt"] if (live_first and live_snap) else None)} files updated")
    state_dir = os.environ.get("GHEYMAT_STATE_DIR") or None
    check = price_check.start(os.environ) if args.history and not quiet else None
    if args.history and not quiet:
        refresh_pound_rate(session, os.environ.get("GHEYMAT_STATE_DIR"), now)
    if args.history or args.backfill:
        history_step(args, out, session, daily, instruments, usd_prices, quiet)
    if args.ai:
        ai_step(out, daily, sampled, snapshot, instruments, not args.defer_news)
    if args.history and not quiet:
        markets_step(out, state_dir)
    metals_step(out, state_dir, sampled, daily)
    write_health(out, snapshot, counts, fingerprint, daily, bool(computed_rates))
    price_check.finish(check, sampled["rates"], observed, os.environ)
    return 0


if __name__ == "__main__":
    sys.exit(main())
