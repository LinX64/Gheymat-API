from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime
from pathlib import Path
from statistics import median

from live_close import _price
from news_archive import tehran_date

NAME = "metal_closes"
CODES = ("gram", "mithqal", "ounce", "emami", "azadi", "half", "quarter", "gerami")
KINDS = ("gold", "coin")
HISTORY_BACKFILL_ENABLED = False
BACKFILL_NAME = "metal_backfill"
BACKFILL_MARK = "backfill"
SOURCE_KEYS = {"emami": "emami1", "azadi": "azadi1", "half": "azadi1_2", "quarter": "azadi1_4", "gerami": "azadi1g"}
MAX_SPREAD_RATIO = 1.5
MAX_LEVEL_RATIO = 1.5
LEVEL_WINDOW = 5
SPIKE_MOVE = 0.10
SPIKE_RUN = 3
JOIN_MIN_OVERLAP = 14
JOIN_SEAM_DAYS = 7


def live_values(rates) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rates if isinstance(rates, list) else []:
        if not isinstance(r, dict) or r.get("code") not in CODES or r.get("kind") not in KINDS:
            continue
        if r["kind"] == "coin":
            buy, sell = r.get("buy"), r.get("sell")
            if _price(sell) or _price(buy):
                out[r["code"]] = {"buy": int(round(buy)) if _price(buy) else None,
                                  "sell": int(round(sell)) if _price(sell) else None}
        elif _price(r.get("price")):
            out[r["code"]] = {"price": float(r["price"])}
    return out


def point(day: str, value: dict) -> dict | None:
    if "price" in value:
        return {"date": day, "price": value["price"]} if _price(value["price"]) else None
    buy, sell = value.get("buy"), value.get("sell")
    price = sell if _price(sell) else buy
    if not _price(price):
        return None
    return {"date": day, "price": float(price), "buy": buy, "sell": sell}


def record_today(store, state_dir, rates, now: datetime, log=print) -> None:
    values = live_values(rates)
    if not values:
        return
    day = tehran_date(now)
    existing = {r["date"]: r for r in store.load(state_dir, NAME, log)}
    codes = dict((existing.get(day) or {}).get("codes") or {})
    codes.update(values)
    store.append(state_dir, NAME, {"date": day, "codes": codes}, log)


def closed_points(records, today: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {c: [] for c in CODES}
    for rec in sorted((r for r in records if r.get("date", "") < today), key=lambda r: r["date"]):
        for code, value in (rec.get("codes") or {}).items():
            if code in out and isinstance(value, dict):
                p = point(rec["date"], value)
                if p is not None:
                    out[code].append(p)
    return out


def _iso_day(text) -> str | None:
    try:
        return date.fromisoformat(text.replace("/", "-")).isoformat()
    except (AttributeError, ValueError):
        return None


def _quotes(raw_day) -> dict[str, tuple]:
    out = {}
    for code, key in SOURCE_KEYS.items():
        row = raw_day.get(key) if isinstance(raw_day, dict) else None
        if isinstance(row, dict):
            out[code] = (row.get("buy"), row.get("sell"))
    return out


def _off_level(prices: list, i: int) -> bool:
    around = prices[max(0, i - LEVEL_WINDOW):i] + prices[i + 1:i + 1 + LEVEL_WINDOW]
    if len(around) < 2:
        return False
    ref = median(around)
    return max(prices[i] / ref, ref / prices[i]) > MAX_LEVEL_RATIO


def _spike_run(code: str, days: list, first: int, last: int, series: dict) -> bool:
    before, day, after = days[first - 1], days[first], days[last + 1]
    own = series[code]
    move_in = math.log(own[day] / own[before])
    move_out = math.log(own[after] / own[days[last]])
    if move_in * move_out >= 0 or min(abs(move_in), abs(move_out)) <= SPIKE_MOVE:
        return False
    if any(abs(math.log(own[d] / own[before])) <= SPIKE_MOVE for d in days[first:last + 1]):
        return False
    others = [math.log(s[day] / s[before]) for c, s in series.items() if c != code and day in s and before in s]
    if not others:
        return True
    together = median(others)
    return not (together * move_in > 0 and abs(together) >= abs(move_in) / 2)


def _screen(by_day: dict, dropped: list) -> tuple[dict[str, dict[str, float]], dict[tuple[str, str], float]]:
    series: dict[str, dict[str, float]] = {c: {} for c in SOURCE_KEYS}
    buys: dict[tuple[str, str], float] = {}
    previous = None
    for day in sorted(by_day):
        quotes = by_day[day]
        if not quotes:
            continue
        stale = quotes == previous
        previous = quotes
        for code, (buy, sell) in quotes.items():
            if stale:
                dropped.append((day, code, "stale"))
            elif not _price(sell):
                dropped.append((day, code, "invalid"))
            elif _price(buy) and max(buy, sell) / min(buy, sell) > MAX_SPREAD_RATIO:
                dropped.append((day, code, "mismatch"))
            else:
                series[code][day] = sell
                if _price(buy) and buy <= sell:
                    buys[(day, code)] = buy
    return series, buys


def _drop_outliers(series: dict[str, dict[str, float]], dropped: list) -> None:
    for code, own in series.items():
        days = sorted(own)
        prices = [own[d] for d in days]
        for day in [d for i, d in enumerate(days) if _off_level(prices, i)]:
            del own[day]
            dropped.append((day, code, "outlier"))


def _drop_spikes(series: dict[str, dict[str, float]], dropped: list) -> None:
    spikes = set()
    for code, own in series.items():
        days = sorted(own)
        for length in range(1, SPIKE_RUN + 1):
            for first in range(1, len(days) - length):
                if _spike_run(code, days, first, first + length - 1, series):
                    spikes.update((d, code) for d in days[first:first + length])
    for day, code in spikes:
        del series[code][day]
        dropped.append((day, code, "spike"))


def _day_records(series: dict[str, dict[str, float]], buys: dict[tuple[str, str], float]) -> list[dict]:
    records = []
    for day in sorted({d for own in series.values() for d in own}):
        codes = {}
        for code, own in series.items():
            if day in own:
                buy = buys.get((day, code))
                codes[code] = {"buy": int(round(buy)) if buy else None, "sell": int(round(own[day]))}
        records.append({"date": day, "codes": codes})
    return records


def clean(raw: dict) -> tuple[list[dict], list[tuple[str, str, str]]]:
    by_day = {_iso_day(k): _quotes(v) for k, v in (raw or {}).items()}
    by_day.pop(None, None)
    dropped: list[tuple[str, str, str]] = []
    series, buys = _screen(by_day, dropped)
    _drop_outliers(series, dropped)
    _drop_spikes(series, dropped)
    return _day_records(series, buys), sorted(dropped)


def join(recorded: list[dict], older: list[dict]) -> list[dict]:
    if not recorded or not older:
        return recorded
    import crypto_history
    known = {p["date"] for p in recorded}
    overlap = [p for p in older if p["date"] in known]
    if len(overlap) < JOIN_MIN_OVERLAP or not all(
            crypto_history.agrees(recorded, part) for part in (overlap, overlap[:JOIN_SEAM_DAYS])):
        return recorded
    first = recorded[0]["date"]
    return [{**p, BACKFILL_MARK: True} for p in older if p["date"] < first] + recorded


def joined(state_dir, today: str, log=print, store=None) -> dict[str, list[dict]]:
    if not state_dir:
        return {}
    if store is None:
        import archive_store as store
    recorded = closed_points(store.load(state_dir, NAME, log), today)
    older = closed_points(store.load(state_dir, BACKFILL_NAME, log), today)
    return {c: join(recorded[c], older[c]) for c in SOURCE_KEYS}


def run(state_dir, rates, now: datetime, load_doc, write_doc, log=print, store=None, known=()) -> int:
    if not state_dir:
        return 0
    try:
        if store is None:
            import archive_store as store
        import crypto_history
        record_today(store, state_dir, rates, now, log)
        today = tehran_date(now)
        written = 0
        older = closed_points(store.load(state_dir, BACKFILL_NAME, log), today) if HISTORY_BACKFILL_ENABLED else {}
        for code, points in closed_points(store.load(state_dir, NAME, log), today).items():
            if not points or code in known:
                continue
            logical = f"v1/history/{code}"
            old = load_doc(logical)
            old_points = old.get("points") if isinstance(old, dict) else None
            real = [p for p in old_points or [] if not (isinstance(p, dict) and p.get(BACKFILL_MARK))]
            merged = crypto_history.merge_points(real, points)
            if code in SOURCE_KEYS:
                merged = join(merged, older.get(code, []))
            if old_points == merged:
                continue
            write_doc(logical, {"code": code, "days": len(merged), "points": merged})
            written += 1
        return written
    except Exception as e:
        log(f"history: gold and coin closes skipped: {type(e).__name__}")
        return 0


def as_daily(records: list[dict]) -> dict:
    codes: dict[str, dict] = {}
    for rec in records:
        for code, value in rec["codes"].items():
            codes.setdefault(code, {})[rec["date"]] = [value["buy"], value["sell"]]
    return {"codes": codes}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Clean a local date-keyed coin archive file into backfill records.")
    ap.add_argument("--source", required=True, help="local JSON: {date: {code: {buy, sell}}}")
    ap.add_argument("--state-dir", help="write the backfill records under this private state directory")
    ap.add_argument("--daily-out", help="write a daily history file for forecast_eval.py --gates")
    args = ap.parse_args(argv)
    import archive_store
    records, dropped = clean(json.loads(Path(args.source).read_text(encoding="utf-8")))
    for day, code, reason in dropped:
        print(f"{day} {code} {reason}")
    print(f"kept {len(records)} days, dropped {len(dropped)} coin days")
    if args.state_dir:
        kept = len(archive_store.load(args.state_dir, BACKFILL_NAME))
        if not archive_store.write(args.state_dir, BACKFILL_NAME, records, kept):
            return 1
    if args.daily_out:
        Path(args.daily_out).write_text(json.dumps(as_daily(records)), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
