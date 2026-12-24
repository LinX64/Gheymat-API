#!/usr/bin/env python3
from __future__ import annotations

import math
import sys
from bisect import bisect_left
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean

sys.path.insert(0, str(Path(__file__).resolve().parent))
import closed_hours as ch

fc = ch.fc
PURE_GRAMS = {"emami": 7.322382, "azadi": 7.322382, "half": 3.6612, "quarter": 1.8306, "gerami": 0.909}
OUNCE_GRAMS = 31.1034768
DOLLAR = "usd"
DOLLAR_AGE = timedelta(days=4)
USUAL_DAYS = 60
BURN_IN = 60
SHRINK = 60
WEDNESDAY = 2
DAY = timedelta(days=1)
WEEK = timedelta(days=fc.HORIZON_DAYS)
SLACK = timedelta(days=fc.TARGET_SLACK_DAYS)


def premiums(code: str, prices: dict, dollar: fc.Series, sessions: list[date], world: ch.World,
             lag: timedelta = DAY) -> dict:
    out = {}
    for day in sessions:
        ounce = world.price(ch.at(day, ch.COIN_CLOSE))
        rate = dollar.close_on_or_before(day - lag, day - DOLLAR_AGE)
        if day in prices and ounce and rate:
            out[day] = math.log(prices[day] * OUNCE_GRAMS / (PURE_GRAMS[code] * ounce * rate[1]))
    return out


def pulls(found: dict) -> dict:
    days = sorted(found)
    return {day: fmean(found[d] for d in days[i - USUAL_DAYS:i]) - found[day]
            for i, day in enumerate(days) if i >= USUAL_DAYS}


def settled_pulls(found: dict) -> dict:
    pull = pulls(found)
    days = sorted(pull)
    return {day: pull[before] for before, day in zip(days, days[1:])}


class Strength:
    def __init__(self, pairs: list[dict]):
        self.days, self.values = [], []
        both = own = 0.0
        by_day: dict = {}
        for pair in pairs:
            by_day.setdefault(pair["known"], []).append(pair)
        for n, day in enumerate(sorted(by_day), 1):
            both += sum(p["world"] * p["local"] for p in by_day[day])
            own += sum(p["world"] ** 2 for p in by_day[day])
            self.days.append(day)
            self.values.append(max(0.0, both / own * n / (n + SHRINK)) if own else 0.0)

    def known_at(self, day: date) -> float | None:
        i = bisect_left(self.days, day + DAY)
        return self.values[i - 1] if i >= BURN_IN else None


def next_day_pairs(code: str, prices: dict, sessions: list[date], world: ch.World, pull: dict,
                   targets: list[date] | None = None) -> list[dict]:
    return [{**p, "code": code, "world": pull[p["last"]], "known": p["day"]}
            for p in ch.daily_pairs(prices, sessions, world, ch.COIN_CLOSE, targets)
            if p["last"] in pull and abs(p["local"]) <= ch.MAX_MOVE]


def next_day_rows(pairs: list[dict], strength: Strength) -> list[dict]:
    out = []
    for pair in pairs:
        beta = strength.known_at(pair["last"])
        if beta is not None:
            out.append({**pair, "week": ch.week_of(pair["day"]), "beta": beta,
                        "closedDays": (pair["day"] - pair["last"]).days - 1,
                        "bands": {"shift": [beta * pair["world"]] * 3, "noChange": [0.0] * 3}})
    return out


def seven_day_pairs(code: str, series: fc.Series, pull: dict) -> list[dict]:
    out = []
    for day, value in pull.items():
        basis, target = series.close_on_or_before(day, day), day + WEEK
        actual = series.close_on_or_before(target, target - SLACK)
        if target <= ch.HISTORY_END and actual is not None and actual[0] > day:
            out.append({"code": code, "last": day, "known": target, "world": value, "basis": basis[1],
                        "actual": actual[1], "local": math.log(actual[1] / basis[1])})
    return out


def week_days(sessions: list[date]) -> dict:
    out: dict = {}
    for day in sessions:
        wednesday = ch.week_of(day) + timedelta(days=(WEDNESDAY - ch.SATURDAY) % 7)
        if wednesday - SLACK <= day <= wednesday:
            out[ch.week_of(day)] = day
    return out


def weekly_rows(pairs: list[dict], series: dict, sessions: list[date], strength: Strength) -> list[dict]:
    chosen, out = {day: week for week, day in week_days(sessions).items()}, []
    for pair in pairs:
        day, beta = pair["last"], strength.known_at(pair["last"])
        if day not in chosen or beta is None:
            continue
        band = fc.method_band(series[pair["code"]], day, fc.DEFAULT_METHOD)
        flat = ch.forecast_learner.no_change_band(series[pair["code"]], day)
        if band is not None and flat is not None:
            out.append({**pair, "week": chosen[day], "beta": beta,
                        "bands": {"shift": [v + beta * pair["world"] for v in band], "default": list(band),
                                  "noChange": flat}})
    return out


def verdict(result: dict, references: tuple) -> bool:
    return all(result["earlier"]["gains"][f"middleVs{ref}"]["strictLow"] > 0
               and result["recent"]["gains"][f"middleVs{ref}"]["gain"] > 0 for ref in references)


def judge(rows: list[dict], references: tuple, keys: tuple) -> dict:
    result = ch.judge(rows, references, keys)
    return {**result, "passes": verdict(result, references)}


def forecasts(data: dict) -> dict:
    codes, world = data["codes"], ch.World(data["world"])
    closes, any_change = ch.usable(codes), ch.session_days(codes)
    sessions = ch.session_days({c: codes[c] for c in PURE_GRAMS})
    dollar, series = fc.Series(closes[DOLLAR]), {c: fc.Series(closes[c]) for c in PURE_GRAMS if c in closes}
    daily, repeated, seven, daily_settled, seven_settled = [], [], [], [], []
    for code in series:
        prices = dict(closes[code])
        pull = pulls(premiums(code, prices, dollar, sessions, world))
        daily += next_day_pairs(code, prices, sessions, world, pull)
        repeated += next_day_pairs(code, prices, sessions, world, pull, any_change)
        seven += seven_day_pairs(code, series[code], pull)
        settled = settled_pulls(premiums(code, prices, dollar, sessions, world, timedelta(0)))
        daily_settled += next_day_pairs(code, prices, sessions, world, settled)
        seven_settled += seven_day_pairs(code, series[code], settled)
    return {"sessions": len(sessions), "daysWithAnyChange": len(any_change),
            "nextDay": next_day_rows(daily, Strength(daily)),
            "nextDayWithRepeatedDays": next_day_rows(repeated, Strength(repeated)),
            "weekly": weekly_rows(seven, series, sessions, Strength(seven)),
            "nextDaySettled": next_day_rows(daily_settled, Strength(daily_settled)),
            "weeklySettled": weekly_rows(seven_settled, series, sessions, Strength(seven_settled))}


def study(data: dict) -> dict:
    made = forecasts(data)
    return {"sessions": made["sessions"], "daysWithAnyChange": made["daysWithAnyChange"],
            "nextDay": judge(made["nextDay"], ("noChange",), ("middle",)),
            "nextDayWithRepeatedDays": judge(made["nextDayWithRepeatedDays"], ("noChange",), ("middle",)),
            "weekly": judge(made["weekly"], ("default", "noChange"), ("middle", "range")),
            "weeklyAroundNoChange": judge(ch.around_no_change(made["weekly"]), ("noChange",), ("middle", "range")),
            "nextDaySettled": judge(made["nextDaySettled"], ("noChange",), ("middle",)),
            "weeklySettled": judge(made["weeklySettled"], ("default", "noChange"), ("middle", "range"))}


if __name__ == "__main__":
    sys.exit(ch.main(study=study))
