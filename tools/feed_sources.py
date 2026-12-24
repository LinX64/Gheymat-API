from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

import endpoints
import gheymat_news
import live_guard
import usd_ticker
from archive_store import write_atomic
from usd_ticker import positive, rate_row

BASE = endpoints.RATES_PRIMARY
UA = ("Mozilla/5.0 (Linux; Android 13; SM-G981B) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Mobile Safari/537.36")
COOKIES = {"cookieconsent_status": "true", "st_bb": "0"}
TOKEN_RE = re.compile(r'param\s*[=:]\s*"([^"]+)"')
HERE = Path(__file__).resolve().parent
HANSHA = endpoints.RATES_SECOND
SOURCES_ENV = "GHEYMAT_SOURCES"
DEFAULT_SOURCES = ("hansha", "bonbast")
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


def quoted_values(ins: dict, raw: dict) -> dict | None:
    key = ins["bonbast_key"]
    if ins["kind"] not in ("currency", "coin"):
        price = positive(raw.get(key))
        return None if price is None else {"price": price}
    quoted = raw.get(f"{key}1" if ins["kind"] == "currency" else key), raw.get(f"{key}2")
    if any(map(usd_ticker.invalid, quoted)):
        return None
    sell, buy = map(to_int, quoted)
    return None if sell is None and buy is None else {"buy": buy, "sell": sell}


def build_snapshot(raw: dict, instruments: list[dict]) -> dict:
    rates = []
    for ins in instruments:
        if ins.get("computed") or not ins.get("bonbast_key"):
            continue
        values = quoted_values(ins, raw)
        if values is not None:
            rates.append(rate_row(ins, **values))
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
        rate = rate_row(ins)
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
    return live_guard.effective_order(order, LIVE_NAME, state, now, primary_short)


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
        return build_snapshot(fetch_raw(session), instruments)
    raise SourceError(f"unknown source {name}")


def collect_sources(session: requests.Session, instruments: list[dict], order: list[str],
                    fetch=fetch_source) -> list[dict]:
    results = []
    for index, name in enumerate(order, start=1):
        try:
            snap = fetch(name, session, instruments)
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


def core_codes(instruments: list[dict]) -> set[str]:
    return {i["code"] for i in instruments if i.get("bonbast_key") and not i.get("computed")}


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
    primary = max(used, key=lambda s: counts[s["source"]])
    fetched_at = min(s["fetchedAt"] for s in used)
    if live_first:
        core = core_codes(instruments)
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


def _sell_of(r: dict):
    v = r.get("sell")
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _shared_usable(r: dict | None) -> bool:
    return r is not None and _sell_of(r) is not None and isinstance(r.get("buy"), (int, float)) \
        and not isinstance(r.get("buy"), bool)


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
        rates.append(rate_row(ins, buy=round(buy_raw), sell=round(sell_raw), computed=True,
                              buyRaw=buy_raw, sellRaw=sell_raw))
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


COIN_NAMES = {"azadi": "azadi", "emami": "emami", "\u00bd azadi": "half", "\u00bc azadi": "quarter", "gerami": "gerami"}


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


def _level(point) -> float | None:
    if not isinstance(point, dict):
        return None
    v = point.get("sell") or point.get("price") or point.get("buy")
    return float(v) if isinstance(v, (int, float)) and 0 < v < math.inf else None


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


def add_tickers(session: requests.Session, snapshot: dict, computed_rates: list[dict], conflicts: dict,
                instruments: list[dict]) -> tuple[dict, tuple[dict, dict]]:
    ticker_stats = ({}, {})
    usd_prices = usd_ticker.fetch(session, ticker_stats)
    taken = {r["code"] for r in snapshot["rates"]} | set(conflicts)
    snapshot["rates"] = merge_rates(snapshot["rates"], computed_rates + usd_ticker.new_rows(usd_prices, instruments, taken),
                                    instruments)
    usd_ticker.annotate(snapshot["rates"], usd_prices)
    return usd_prices, ticker_stats
