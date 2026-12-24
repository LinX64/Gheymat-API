from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from arch.bootstrap import CircularBlockBootstrap
from requests.adapters import HTTPAdapter, Retry

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tools")]
import endpoints
import saved_record
from accuracy_report import encrypt_report

REPOSITORY, ZONE = "LinX64/Gheymat-API", "Asia/Tehran"
FIRST, LAST = "2021-11-12", "2025-10-19"
PARTS = {"first half": (FIRST, "2023-10-31"), "second half": ("2023-11-01", LAST), "last year": ("2024-10-20", LAST)}
WEIGHT, EVENING, MORNING = 0.3, pd.Timedelta("-2h"), pd.Timedelta("8h")
MAX_MOVE, MAX_AGE = 0.25, pd.Timedelta("3h")
BLOCK, DRAWS, SEED = 14, 10_000, 20261224
TAILS = (0.0025, 0.025, 0.975, 0.9975)
EXPECTED_DAYS = 1410
PAGE, DAY = pd.Timedelta("1500h"), pd.Timedelta("1D")
KEYS = {"owner": "GHEYMAT_OWNER_PUBKEY", "study": "STUDY_PUBKEY"}


def saved_gold() -> pd.Series:
    prices = pd.Series(saved_record.load(REPOSITORY)["daily"]["gram"])
    prices.index = pd.to_datetime(prices.index)
    return prices.sort_index()


def world_gold() -> pd.Series:
    session, closes = requests.Session(), {}
    retry = Retry(5, backoff_factor=1, status_forcelist=(429, 500, 502, 503))
    session.mount("https://", HTTPAdapter(max_retries=retry))
    first, last = (pd.Timestamp(day, tz=ZONE) for day in (FIRST, LAST))
    for start in pd.date_range(first - DAY, last + DAY, freq=PAGE):
        span = {"startAt": int(start.timestamp()), "endAt": int((start + PAGE).timestamp())}
        reply = session.get(endpoints.CANDLES_DEEP, params={"type": "1hour", "symbol": "PAXG-USDT", **span}, timeout=20)
        reply.raise_for_status()
        closes |= {int(row[0]) + 3600: float(row[2]) for row in reply.json()["data"]}
    prices = pd.Series(closes).sort_index()
    prices.index = pd.to_datetime(prices.index, unit="s", utc=True)
    return prices


def shuffled(gold: pd.Series) -> pd.Series:
    moves = np.log(gold).diff().fillna(0)
    return np.exp(moves.sample(frac=1, random_state=SEED).cumsum().set_axis(gold.index))


def nights(gold: pd.Series, world: pd.Series) -> pd.DataFrame:
    days = pd.DataFrame({"move": np.log(gold / gold.shift(freq="D"))}).loc[FIRST:LAST]
    for name, hour in (("evening", EVENING), ("morning", MORNING)):
        moment = (days.index + hour).tz_localize(ZONE).tz_convert("UTC")
        days[name] = world.reindex(moment, method="ffill", tolerance=MAX_AGE).to_numpy()
    days["night"] = np.log(days.morning / days.evening)
    return days[days.move.abs() <= MAX_MOVE].dropna()


def gain(plain: np.ndarray, shifted: np.ndarray) -> float:
    return 1 - shifted.sum() / plain.sum()


def score(days: pd.DataFrame, weight: float = WEIGHT) -> dict:
    errors = days.move.abs().to_numpy(), (days.move - weight * days.night).abs().to_numpy()
    draws = CircularBlockBootstrap(BLOCK, *errors, seed=SEED).apply(gain, DRAWS)
    return {"days": len(days), "gain": float(gain(*errors)), "tails": np.quantile(draws, TAILS).tolist()}


def study(gold: pd.Series, world: pd.Series) -> dict:
    days = nights(gold, world)
    whole, parts = score(days), {name: score(days.loc[start:end]) for name, (start, end) in PARTS.items()}
    return {
        "passes": bool(whole["tails"][0] > 0 and min(part["gain"] for part in parts.values()) > 0),
        "whole": whole,
        "parts": parts,
        "weights": {weight: score(days, weight) for weight in (0.5, 0.66, 1.0)},
        "years": {year: score(part) for year, part in days.groupby(days.index.year)},
        "changed days": score(days[days.move != 0]),
        "without the average night": score(days.assign(night=days.night - days.night.mean())),
    }


def main(step: str) -> None:
    gold, world = saved_gold(), world_gold()
    found = {"step": step, **study(gold if step == "run" else shuffled(gold), world)}
    if step == "run" and found["whole"]["days"] != EXPECTED_DAYS:
        raise SystemExit(f"gold night: void, {found['whole']['days']} days")
    for name, key in KEYS.items():
        folder = Path(".study-out", name)
        folder.mkdir(parents=True)
        (folder / "result.bin").write_bytes(encrypt_report(os.environ[key], json.dumps(found).encode()))
    print(f"gold night: {step} sealed, {found['whole']['days']} days")


if __name__ == "__main__":
    main(sys.argv[1])
