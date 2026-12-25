from __future__ import annotations

import live_morning as base
import pandas as pd

NOON = pd.Timedelta("12h")


def noon_row(prices: pd.DataFrame, coin: str, day: pd.Timestamp) -> tuple[float, float]:
    shift, _ = base.coin_row(prices, coin, day)
    return shift, base.move(prices[coin], day + base.MORNING, day + NOON)


def study(prices: pd.DataFrame) -> dict:
    opened = base.open_days(prices)
    days = base.errors([(day, noon_row(prices, coin, day)) for day in opened for coin in base.COINS])
    looks = [base.verdict(days.head(look)) for look in base.LOOKS["coins"] if look <= len(days)]
    return {"noon": {"openDays": len(days), "looks": looks}}


def main() -> None:
    base.study = study
    base.main()


if __name__ == "__main__":
    main()
