from __future__ import annotations

from pathlib import Path

import live_morning as base
import pandas as pd

NOON = pd.Timedelta("12h")


def noon_row(prices: pd.DataFrame, coin: str, day: pd.Timestamp) -> tuple[float, float]:
    shift, _ = base.coin_row(prices, coin, day)
    return shift, base.move(prices[coin], day + base.MORNING, day + NOON)


def scored(prices: pd.DataFrame) -> pd.DataFrame:
    return base.errors([(day, noon_row(prices, coin, day)) for day in base.open_days(prices) for coin in base.COINS])


def study(prices: pd.DataFrame) -> dict:
    days = scored(prices)
    looks = [base.verdict(days.head(look)) for look in base.LOOKS["coins"] if look <= len(days)]
    return {"noon": {"openDays": len(days), "looks": looks}}


def main() -> None:
    base.study = study
    base.main()
    Path("live-morning.bin").rename("live-noon.bin")


if __name__ == "__main__":
    main()
