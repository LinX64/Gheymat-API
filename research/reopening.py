from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from arch.bootstrap import CircularBlockBootstrap
from requests.adapters import HTTPAdapter, Retry

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tools")]
import endpoints
import gheymat_ai
import gheymat_forecast
import gheymat_reader
import gheymat_seal
import saved_record
from accuracy_report import encrypt_report

REPOSITORY, ZONE = "LinX64/Gheymat-API", "Asia/Tehran"
SNAPSHOT = "70e8b4b7e6d9475368eda33c4c8086683ebcc600"
FIRST, LAST = pd.Timestamp("2020-10-24"), pd.Timestamp("2025-10-19")
HOLE = pd.Timestamp("2023-05-01"), pd.Timestamp("2023-11-30")
COINS = list(gheymat_forecast.COINS)
FRIDAY, DAY, HOUR = 4, pd.Timedelta("1D"), pd.Timedelta("1h")
WEIGHT, MAX_MOVE, EARLIER = 0.5, 0.25, 20
BLOCK, DRAWS, SEED = 4, 10_000, 20261225
STRICT, USUAL = 0.0025, 0.025
CLOCK_HOURS, LATE_HOUR, NEAR, LATE_RATIO, YEAR_DATES = (18, 29), 33, 0.005, 1.5, 100
MARGIN_DAYS, MARGIN_DATES = 15, 10
MAX_AGE, OVERLAP_SHARE, OVERLAP_DATES = 3 * HOUR, 0.9, 60
MIN_REOPENINGS, MIN_MOVING = 120, 0.8
EXPECTED = 245
PAGE = 750 * HOUR
KEYS = {"owner": "GHEYMAT_OWNER_PUBKEY", "study": "STUDY_PUBKEY"}


def session() -> requests.Session:
    made = requests.Session()
    made.mount("https://", HTTPAdapter(max_retries=Retry(5, backoff_factor=1, status_forcelist=(429, 500, 502, 503))))
    return made


def published_closes() -> pd.DataFrame:
    sealer, logical = gheymat_reader.Reader.from_env(), "v1/daily.json"
    path = sealer.opaque_path(logical)
    reply = session().get(f"https://api.github.com/repos/{REPOSITORY}/contents/{path}", params={"ref": SNAPSHOT},
                          headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                                   "Accept": "application/vnd.github.raw+json"}, timeout=30)
    reply.raise_for_status()
    with tempfile.TemporaryDirectory() as work:
        saved = Path(work, path)
        saved.parent.mkdir(parents=True)
        saved.write_bytes(reply.content)
        codes = gheymat_seal.load_published(Path(work), logical, sealer)["codes"]
    closes = pd.DataFrame({code: dict(gheymat_forecast.clean_series(gheymat_ai.points_from_series(series)))
                           for code, series in codes.items()})
    closes.index = pd.to_datetime(closes.index)
    return closes.sort_index().asfreq("D")


def world_bitcoin() -> pd.Series:
    http, closes = session(), {}
    for start in pd.date_range((FIRST - DAY).tz_localize(ZONE), (LAST + 3 * DAY).tz_localize(ZONE), freq=PAGE):
        span = {"startAt": int(start.timestamp()), "endAt": int((start + PAGE).timestamp())}
        reply = http.get(endpoints.CANDLES_DEEP, params={"type": "30min", "symbol": "BTC-USDT", **span}, timeout=20)
        reply.raise_for_status()
        closes |= {int(row[0]) + 1800: float(row[2]) for row in reply.json()["data"]}
    prices = pd.Series(closes).sort_index()
    prices.index = pd.to_datetime(prices.index, unit="s", utc=True)
    return prices


def read() -> dict:
    found = saved_record.load(REPOSITORY)
    daily = pd.DataFrame(found["daily"])
    daily.index = pd.to_datetime(daily.index)
    points = pd.Series(found["points"]["usdt"]).sort_index()
    points.index = pd.to_datetime(points.index, unit="s", utc=True)
    return {"closes": published_closes(), "daily": daily.sort_index().asfreq("D"), "points": points}


def moved(closes: pd.DataFrame) -> pd.DataFrame:
    return closes.notna() & closes.ne(closes.ffill().shift())


def changed(closes: pd.DataFrame) -> pd.Series:
    return moved(closes).any(axis=1) & (closes.index.day_of_week != FRIDAY)


def currencies(closes: pd.DataFrame) -> list[str]:
    rows = json.loads((ROOT.parent / "tools" / "instruments.json").read_text(encoding="utf-8"))
    return [row["code"] for row in rows
            if row["kind"] == "currency" and not row.get("computed") and row["code"] in closes]


def reopenings(closes: pd.DataFrame, tether: pd.Series, opened: pd.Series, codes: list[str] = COINS) -> pd.DataFrame:
    known, days, rows = closes[COINS].notna().any(axis=1) | (closes.index.day_of_week == FRIDAY), closes.index[opened], []
    for left, day in zip(days, days[1:]):
        if day - left < 2 * DAY or not FIRST <= day <= LAST or not known[left:day].all():
            continue
        for code in codes:
            prices = closes.loc[left:day, code]
            if prices.iloc[[0, -1]].isna().any():
                continue
            before = prices.iloc[:-1].ffill()
            start = before.index[before.ne(before.shift())][-1]
            rows.append({"day": day, "code": code, "closed": (day - left).days - 1,
                         "move": np.log(prices.iloc[-1] / before.iloc[-1]),
                         "signal": np.log(tether.get(day - DAY, np.nan) / tether.get(start, np.nan))})
    found = pd.DataFrame(rows, columns=["day", "code", "closed", "move", "signal"])
    return found[(found.move.abs() <= MAX_MOVE) & (found.signal.abs() <= MAX_MOVE)]


def date_distances(closes: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    ours, saved = closes[COINS].loc[FIRST:LAST], daily[COINS]
    distance = pd.DataFrame({shift: np.log(ours / saved.shift(-shift).reindex(ours.index)).abs().stack()
                             for shift in (-1, 0, 1)}).dropna()
    return distance[distance.max(axis=1) <= MAX_MOVE]


def by_year(distance: pd.DataFrame):
    return distance.groupby(distance.index.get_level_values(0).year)


def counts(inputs: dict) -> dict:
    closes, tether = inputs["closes"], inputs["daily"]["usdt"]
    rows = reopenings(closes, tether, changed(closes[COINS]))
    days = rows.groupby("day").signal.agg(lambda signals: (signals != 0).any())
    return {"reopenings": len(days), "moving": float(days.mean()),
            "years": {int(year): len(part) for year, part in days.groupby(days.index.year)},
            "comparable": {int(year): len(part) for year, part in by_year(date_distances(closes, inputs["daily"]))}}


def at_local(index: pd.DatetimeIndex, hour: int) -> pd.DatetimeIndex:
    return (index + hour * HOUR).tz_localize(ZONE, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")


def without_margin(gap: pd.DataFrame) -> pd.DataFrame:
    days = gap.asfreq("D")
    around = np.stack([days.shift(shift) for shift in range(-MARGIN_DAYS, MARGIN_DAYS + 1) if shift])
    enough = np.isfinite(around).sum(axis=0) >= MARGIN_DATES
    return (days - np.nanmedian(around, axis=0)).where(enough).dropna(how="all")


def clock_check(daily: pd.DataFrame, world: pd.Series) -> dict:
    ratio = (daily.btc / daily.usdt).loc[FIRST:LAST].dropna()
    distance = without_margin(pd.DataFrame({
        hour: np.log(ratio / world.reindex(at_local(ratio.index, hour), method="ffill", tolerance=MAX_AGE).to_numpy())
        for hour in range(37)
    })).abs()
    years = {str(year): part for year, part in distance.groupby(distance.index.year) if len(part) >= YEAR_DATES}
    parts = {"all": distance, "fridays": distance[distance.index.day_of_week == FRIDAY], **years}
    found = {}
    for name, part in parts.items():
        middle = part.median()
        hour = int(middle.idxmin())
        found[name] = {"dates": len(part), "hour": hour, "distance": middle[hour], "late": middle[LATE_HOUR],
                       "holds": bool(CLOCK_HOURS[0] <= hour <= CLOCK_HOURS[1] and middle[hour] <= NEAR
                                     and middle[LATE_HOUR] >= LATE_RATIO * middle[hour])}
    return {"holds": all(part["holds"] for part in found.values()), "hour": found["all"]["hour"], "parts": found}


def overlap_check(tether: pd.Series, points: pd.Series, hour: int) -> dict:
    values = tether.loc[LAST + DAY:].dropna()
    last = points.reindex(at_local(values.index, hour), method="ffill", tolerance=MAX_AGE).to_numpy()
    distance = np.abs(np.log(values / last)).dropna()
    share = float((distance <= NEAR).mean())
    return {"holds": len(distance) >= OVERLAP_DATES and share >= OVERLAP_SHARE, "dates": len(distance), "share": share}


def dates_check(closes: pd.DataFrame, daily: pd.DataFrame) -> dict:
    years = by_year(date_distances(closes, daily)).mean()
    nearer = years[0] < years[[-1, 1]].min(axis=1)
    return {"holds": sorted(years.index) == list(range(FIRST.year, LAST.year + 1)) and bool(nearer.all()),
            "years": years.to_dict("index")}


def date_table(closes: pd.DataFrame, daily: pd.DataFrame) -> dict:
    distance = date_distances(closes, daily)
    days, codes = (distance.index.get_level_values(level) for level in (0, 1))
    far = distance[distance[0] > NEAR]
    return {"months": distance.groupby(days.strftime("%Y-%m")).mean().to_dict("index"),
            "coins": distance.groupby(codes + days.strftime(" %Y-%m")).mean().to_dict("index"),
            "far": [[f"{day:%Y-%m-%d}", code, *row] for (day, code), row in zip(far.index, far.to_numpy().tolist())]}


def gain(plain: np.ndarray, made: np.ndarray) -> float:
    return 1 - made.sum() / plain.sum()


def score(rows: pd.DataFrame, weight: float = WEIGHT, average: pd.Series | None = None) -> dict:
    basis = 0 if average is None else rows.day.map(average)
    errors = pd.DataFrame({"plain": (rows.move - basis).abs(), "made": (rows.move - weight * rows.signal).abs()})
    days = errors.groupby(rows.day).mean()
    weeks = days.resample("W-FRI").sum().to_numpy().T
    best = (weeks[0] - weeks[1]).argmax()
    draws = CircularBlockBootstrap(BLOCK, *weeks, seed=SEED).apply(gain, DRAWS)
    return {"days": len(days), "gain": float(gain(*weeks)), "plain": days.plain.mean(), "made": days.made.mean(),
            "without its best week": float(gain(*np.delete(weeks, best, axis=1))),
            "strict": np.quantile(draws, [STRICT, 1 - STRICT]).tolist(),
            "usual": np.quantile(draws, [USUAL, 1 - USUAL]).tolist()}


def earlier_average(rows: pd.DataFrame) -> pd.Series:
    return rows.groupby("day").move.mean().expanding(EARLIER).mean().shift().fillna(0)


def readings(closes: pd.DataFrame, tether: pd.Series, rows: pd.DataFrame, opened: pd.Series) -> dict:
    parts = {"one closed day": rows[rows.closed == 1], "longer closures": rows[rows.closed > 1],
             "without the hole": rows[~rows.day.between(*HOLE)],
             **{code: rows[rows.code == code] for code in COINS},
             **{str(year): part for year, part in rows.groupby(rows.day.dt.year)},
             "dollar": reopenings(closes, tether, opened, ["usd"])}
    return {**{name: score(part) for name, part in parts.items() if len(part)}, "weight one": score(rows, weight=1)}


def study(closes: pd.DataFrame, tether: pd.Series) -> dict:
    opened = changed(closes[COINS])
    any_change = changed(closes[COINS + currencies(closes)])
    after_friday = opened | (pd.Series(closes.index.day_of_week, closes.index).shift() == FRIDAY)
    rows = reopenings(closes, tether, opened)
    days = rows.day.drop_duplicates().sort_values()
    middle = days.iloc[len(days) // 2]
    parts = {"whole": score(rows), "against the average move": score(rows, average=earlier_average(rows)),
             "any change opens": score(reopenings(closes, tether, any_change)),
             "after every friday": score(reopenings(closes, tether, after_friday)),
             "first half": score(rows[rows.day < middle]), "second half": score(rows[rows.day >= middle])}
    marks = {"whole": parts["whole"]["strict"][0] > 0,
             **{name: parts[name]["usual"][0] > 0
                for name in ("against the average move", "any change opens", "after every friday")},
             "halves": min(parts["first half"]["gain"], parts["second half"]["gain"]) > 0}
    return {"passes": all(marks.values()), "marks": marks, "parts": parts,
            "readings": readings(closes, tether, rows, opened)}


def made_up(inputs: dict, world: pd.Series) -> dict:
    rng = np.random.default_rng(SEED)

    def walk(moves: pd.Series | pd.DataFrame) -> pd.Series | pd.DataFrame:
        return np.exp((moves * rng.normal(0, 0.01, moves.shape)).cumsum())

    closes, daily, points = inputs["closes"], inputs["daily"], inputs["points"]
    prices = walk(moved(closes).astype(float))
    span = pd.date_range(min(closes.index[0], daily.index[0]), max(closes.index[-1], daily.index[-1]))
    tether = walk(pd.Series(1.0, span))
    midnight = world.reindex(at_local(daily.index, 24), method="ffill", tolerance=MAX_AGE).to_numpy()
    saved = prices.reindex(index=daily.index, columns=daily.columns)
    saved["usdt"] = tether
    saved["btc"] = saved.usdt * midnight * 0.995
    dates = (points.index - pd.Timedelta("1min")).tz_convert(ZONE).tz_localize(None).normalize()
    return {"closes": prices.where(closes.notna()), "daily": saved.where(daily.notna()),
            "points": pd.Series(tether.reindex(dates).to_numpy(), points.index)}


def checks_of(inputs: dict, world: pd.Series) -> dict:
    found, clock = counts(inputs), clock_check(inputs["daily"], world)
    return {"clock": clock, "overlap": overlap_check(inputs["daily"].usdt, inputs["points"], clock["hour"]),
            "dates": dates_check(inputs["closes"], inputs["daily"]),
            "enough": {"holds": found["reopenings"] >= MIN_REOPENINGS and found["moving"] >= MIN_MOVING, **found}}


def decide(inputs: dict, world: pd.Series, expected: int) -> dict:
    checks = checks_of(inputs, world)
    if checks["enough"]["reopenings"] != expected or not all(check["holds"] for check in checks.values()):
        return {"scored": False, "checks": checks}
    return {"scored": True, "checks": checks, **study(inputs["closes"], inputs["daily"].usdt)}


def main(step: str) -> None:
    inputs = read()
    print(f"reopening: {json.dumps(counts(inputs))}")
    if step == "count":
        return
    world, expected = world_bitcoin(), EXPECTED
    found = {"step": step, "table": date_table(inputs["closes"], inputs["daily"])}
    if step != "run":
        found["real checks"] = checks_of(inputs, world)
        inputs = made_up(inputs, world)
        expected = counts(inputs)["reopenings"]
    found |= decide(inputs, world, expected)
    for name, key in KEYS.items():
        folder = Path(".study-out", name)
        folder.mkdir(parents=True)
        (folder / "result.bin").write_bytes(encrypt_report(os.environ[key], json.dumps(found, default=float).encode()))
    print(f"reopening: {step} sealed, scored {found['scored']}")


if __name__ == "__main__":
    main(sys.argv[1])
