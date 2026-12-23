from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from datetime import date, timedelta
from pathlib import Path

ARCHIVE = Path(__file__).resolve().parent.parent / "archive"
SWITCH_ENV = "GHEYMAT_LONG_HISTORY_REBUILD"
FIRST_YEAR = 1978
CUTOFF = "2018-01-01"
LOOKBACK_DAYS = 10
PER_USD = "perUsd"
USD_PER_UNIT = "usdPerUnit"
FRED = {
    "eur": ("DEXUSEU", USD_PER_UNIT),
    "gbp": ("DEXUSUK", USD_PER_UNIT),
    "aud": ("DEXUSAL", USD_PER_UNIT),
    "chf": ("DEXSZUS", PER_USD),
    "cad": ("DEXCAUS", PER_USD),
    "sek": ("DEXSDUS", PER_USD),
    "nok": ("DEXNOUS", PER_USD),
    "dkk": ("DEXDNUS", PER_USD),
    "jpy": ("DEXJPUS", PER_USD),
    "cny": ("DEXCHUS", PER_USD),
    "inr": ("DEXINUS", PER_USD),
    "myr": ("DEXMAUS", PER_USD),
    "thb": ("DEXTHUS", PER_USD),
    "sgd": ("DEXSIUS", PER_USD),
    "hkd": ("DEXHKUS", PER_USD),
}
NOT_DERIVED_BEFORE = {
    "eur": ("1999-01-01", "not-yet-issued"),
    "inr": ("1993-03-01", "official-rate-only"),
    "cny": ("1994-01-01", "official-rate-only"),
}


def enabled() -> bool:
    return os.environ.get(SWITCH_ENV, "").strip().lower() == "on"


def _positive(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _raw_points(item: dict) -> dict[str, float]:
    points = {}
    for p in item.get("ps", []):
        price = p.get("sp") or p.get("bp")
        if p.get("ts") and _positive(price):
            points[p["ts"][:10]] = float(price)
    return points


def dollar_points(data: list[dict]) -> dict[str, float]:
    return next((_raw_points(item) for item in data if item.get("ab") == "usd"), {})


def observed_points(item: dict, dollar: dict[str, float], unit: int = 1) -> list[dict]:
    copy_of_dollar = item.get("ab") != "usd"
    return [
        {"date": day, "price": price * unit, "basis": "observed", "confidence": "unverified"}
        for day, price in sorted(_raw_points(item).items())
        if not (copy_of_dollar and day < CUTOFF and dollar.get(day) == price)
    ]


def _nearest(rates: dict, day: str) -> tuple[str, float] | None:
    start = date.fromisoformat(day)
    for back in range(LOOKBACK_DAYS + 1):
        key = (start - timedelta(days=back)).isoformat()
        if _positive(rates.get(key)):
            return key, float(rates[key])
    return None


def derived_points(code: str, unit: int, dollar: dict[str, float], world: dict, taken=frozenset()) -> list[dict]:
    series = world.get(code)
    if code == "usd" or not series:
        return []
    first = NOT_DERIVED_BEFORE.get(code, ("", ""))[0]
    points = []
    for day, usd in sorted(dollar.items()):
        if day >= CUTOFF or day < first or day in taken:
            continue
        found = _nearest(series["rates"], day)
        if found is None:
            continue
        _, rate = found
        per_usd = rate if series["quote"] == PER_USD else 1 / rate
        points.append({
            "date": day,
            "price": round(usd / per_usd * unit, 4),
            "basis": "derived",
            "confidence": "low",
        })
    return points


def gaps(code: str, points: list[dict]) -> list[dict]:
    covered = {int(p["date"][:4]) for p in points}
    first, early_reason = NOT_DERIVED_BEFORE.get(code, ("", ""))
    out: list[dict] = []
    end = min((int(p["date"][:4]) for p in points if p["date"] >= CUTOFF), default=int(CUTOFF[:4]))
    for year in range(FIRST_YEAR, end):
        if year in covered:
            continue
        reason = early_reason if f"{year}-12-31" < first else "no-data"
        if out and out[-1]["to"] == year - 1 and out[-1]["reason"] == reason:
            out[-1]["to"] = year
        else:
            out.append({"from": year, "to": year, "reason": reason})
    return out


def load_world(path: Path) -> dict:
    try:
        world = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return world if isinstance(world, dict) else {}


def import_fred(folder: Path, days: list[str]) -> dict:
    world = {}
    for code, (series, quote) in FRED.items():
        path = folder / f"{series}.csv"
        if not path.is_file():
            print(f"{code}: {series}.csv missing", file=sys.stderr)
            continue
        rates = {}
        with path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    rates[row["observation_date"]] = float(row[series])
                except (KeyError, TypeError, ValueError):
                    continue
        picked = dict(filter(None, (_nearest(rates, day) for day in days)))
        if picked:
            world[code] = {"series": series, "quote": quote, "rates": picked}
    return world


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fred", type=Path, required=True, help="folder of FRED <SERIES>.csv downloads")
    ap.add_argument("--archive", type=Path, default=ARCHIVE / "all.json")
    ap.add_argument("--out", type=Path, default=ARCHIVE / "world_rates.json")
    args = ap.parse_args()
    dollar = dollar_points(json.loads(args.archive.read_text(encoding="utf-8")))
    world = import_fred(args.fred, sorted(d for d in dollar if d < CUTOFF))
    if not world:
        print("no rates imported", file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(world, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(world)} series written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
