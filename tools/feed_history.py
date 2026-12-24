from __future__ import annotations

import json
import random
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

import crypto_history
import feed_publish
import rebuild_long_history
from feed_publish import _reader, _writer, write
from feed_sources import HERE, _level, fetch_archive
from gheymat_seal import load_published
from live_close import _price

ARCHIVE_START = "2012-10-09"
BLOCK_RUN = 4

ARCHIVE_GUARD_DAYS = 1000


def load_daily(out: Path) -> dict:
    daily = load_published(out, "v1/daily.json", feed_publish.SEALER)
    if isinstance(daily, dict) and isinstance(daily.get("codes"), dict) and isinstance(daily.get("start"), str):
        return daily
    return {"start": ARCHIVE_START, "codes": {}}


def archive_shrank(out: Path, daily: dict) -> tuple[int, int] | None:
    previous = load_published(out, "health", feed_publish.SEALER)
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


INTRADAY_DAYS = 7
INTRADAY_REPAIRS = HERE / "intraday_repairs.json"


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

    def repairs_point(entry: dict, ts: str, level: float | None) -> bool:
        factor = entry["belowFactor"]
        return code in entry["codes"] and entry["from"] <= ts < entry["to"] and (
            factor is None or (level is not None and reference is not None and level * factor < reference))

    return [p for p in points if not isinstance(p, dict)
            or not any(repairs_point(entry, str(p.get("ts", "")), _level(p)) for entry in repairs)]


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
        previous = load_published(out, f"v1/intraday/{r['code']}", feed_publish.SEALER)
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
