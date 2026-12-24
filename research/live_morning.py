from __future__ import annotations

import json
import os
import sys
from operator import itemgetter
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter, Retry
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import day_record
import endpoints
import headline_log
from accuracy_report import encrypt_report

ZONE, FIRST, FIRST_NIGHT = "Asia/Tehran", "2026-12-26", "2026-12-24"
COINS, GOLD, TETHER, WORLD = day_record.fc.COINS, "gram", day_record.TETHER, "world"
FRIDAY = day_record.fc.FRIDAY
LOOKS = {"coins": (60, 120, 240), "gold": (24, 72)}
COIN_WEIGHT, GOLD_WEIGHT = 0.2, 0.3
EVENING_BEFORE, MORNING, CLOSE, MIDNIGHT = (pd.Timedelta(t) for t in ("-2h", "8h", "20h45min", "24h"))
FRESH, STILL, PAGE = pd.Timedelta("3h"), pd.Timedelta("5D"), pd.Timedelta("1500h")
MAX_MOVE = 0.25
BLOCK, LEVEL = 5, 0.99
NEWEST = 5


class NewestFiles(day_record.GitHub):
    def get(self, path: str, **params) -> requests.Response:
        return super().get(path, **params | ({"per_page": NEWEST} if params else {}))


def nights(records: list[dict]) -> list[dict]:
    return sorted((record for record in records if record.get("hourlyAll")), key=itemgetter("day"), reverse=True)


def missing(kept: list[dict]) -> int:
    return len(pd.date_range(FIRST_NIGHT, kept[0]["day"])) - len(kept)


def recorded(kept: list[dict]) -> pd.DataFrame:
    prices = pd.DataFrame({code: {stamp: sell or buy or np.nan for record in kept
                                  for stamp, sell, buy in record["hourlyAll"].get(code, [])}
                           for code in (*COINS, GOLD, TETHER)}, dtype=float)
    prices.index = pd.to_datetime(prices.index, utc=True).tz_convert(ZONE)
    return prices.sort_index()


def world_gold(first: pd.Timestamp, last: pd.Timestamp) -> pd.Series:
    session, closes = requests.Session(), {}
    retry = Retry(5, backoff_factor=1, status_forcelist=(429, 500, 502, 503))
    session.mount("https://", HTTPAdapter(max_retries=retry))
    for start in pd.date_range(first - FRESH, last, freq=PAGE):
        span = {"startAt": int(start.timestamp()), "endAt": int((start + PAGE).timestamp())}
        reply = session.get(endpoints.CANDLES_DEEP, params={"type": "1hour", "symbol": "PAXG-USDT", **span}, timeout=20)
        reply.raise_for_status()
        rows = reply.json()["data"]
        if not rows:
            raise ValueError("no world prices")
        closes |= {int(row[0]) + 3600: float(row[2]) for row in rows}
    prices = pd.Series(closes, name=WORLD).sort_index()
    prices.index = pd.to_datetime(prices.index, unit="s", utc=True).tz_convert(ZONE)
    return prices.loc[:last]


def newest(prices: pd.Series, moment: pd.Timestamp) -> float:
    found = prices.loc[moment - FRESH:moment].dropna()
    return found.iloc[-1] if len(found) else np.nan


def move(prices: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> float:
    moved = np.log(newest(prices, end) / newest(prices, start))
    return moved if abs(moved) <= MAX_MOVE else np.nan


def resting_since(prices: pd.Series, moment: pd.Timestamp) -> pd.Timestamp:
    known = prices.loc[:moment].dropna()
    other = known.index[known != known.iloc[-1]] if len(known) else known.index
    return known.index[known.index > other[-1]][0] if len(other) else pd.NaT


def coin_row(prices: pd.DataFrame, coin: str, day: pd.Timestamp) -> tuple[float, float]:
    morning = day + MORNING
    since = resting_since(prices[coin], morning)
    if not morning - since <= STILL:
        return np.nan, np.nan
    signal = sum(move(prices[code], since, morning) for code in (GOLD, TETHER, WORLD)) / 2
    return COIN_WEIGHT * signal, move(prices[coin], morning, day + CLOSE)


def gold_row(prices: pd.DataFrame, day: pd.Timestamp) -> tuple[float, float]:
    night = move(prices[WORLD], day + EVENING_BEFORE, day + MORNING)
    return GOLD_WEIGHT * night, move(prices[GOLD], day, day + MIDNIGHT)


def open_days(prices: pd.DataFrame) -> list[pd.Timestamp]:
    days = pd.date_range(pd.Timestamp(FIRST, tz=ZONE), prices.index[-1] - MIDNIGHT, freq="D")
    return [day for day in days if day.day_of_week != FRIDAY
            and any(abs(move(prices[coin], day + MORNING, day + CLOSE)) > 0 for coin in COINS)]


def errors(rows: list[tuple[pd.Timestamp, tuple[float, float]]]) -> pd.DataFrame:
    found = pd.DataFrame([(day, *row) for day, row in rows], columns=["day", "forecast", "move"]).dropna()
    sizes = pd.DataFrame({"plain": found.move.abs(), "shifted": (found.move - found.forecast).abs()})
    return sizes.groupby(found.day).mean()


def verdict(days: pd.DataFrame) -> dict:
    blocks = days.groupby(np.arange(len(days)) // BLOCK).sum()
    plain, count = blocks.plain.sum(), len(blocks)
    gain = 1 - blocks.shifted.sum() / plain
    spread = np.sqrt((((blocks.shifted - (1 - gain) * blocks.plain) / plain) ** 2).sum() * count / (count - 1))
    low, high = stats.t.interval(LEVEL, count - 1, loc=gain, scale=spread)
    return {"days": len(days), "gain": float(gain), "low": float(low), "high": float(high)}


def study(prices: pd.DataFrame) -> dict:
    opened = open_days(prices)
    found = {"coins": errors([(day, coin_row(prices, coin, day)) for day in opened for coin in COINS]),
             "gold": errors([(day, gold_row(prices, day)) for day in opened])}
    return {name: {"openDays": len(days),
                   "looks": [verdict(days.head(look)) for look in LOOKS[name] if look <= len(days)]}
            for name, days in found.items()}


def main() -> None:
    keys = headline_log.state_keys({headline_log.STATE_ENV: os.environ[headline_log.STATE_ENV]}, day_record.INFO)
    _, records, problems = day_record.stored_days(NewestFiles(os.environ), keys)
    if problems:
        sys.exit(f"live morning: {len(problems)} files could not be read, nothing scored")
    kept = nights(records)
    prices = recorded(kept)
    found = study(prices.join(world_gold(prices.index[0], prices.index[-1]), how="outer"))
    sealed = encrypt_report(os.environ["GHEYMAT_OWNER_PUBKEY"], json.dumps(found).encode())
    Path("live-morning.bin").write_bytes(sealed)
    counts = ", ".join(f"{name} {part['openDays']} open days, {len(part['looks'])} looks"
                       for name, part in found.items())
    print(f"live morning: {counts}, {len(kept)} nights, {missing(kept)} missing")


if __name__ == "__main__":
    main()
