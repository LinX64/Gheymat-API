import json
import os
from pathlib import Path

import pandas as pd

import live_morning as study
import saved_record

points = saved_record.load("LinX64/Gheymat-API")["points"]
hours = pd.date_range("2025-10-20 04:55", "2026-07-05 00:00", freq="h", tz=study.ZONE)
prices = pd.DataFrame(index=hours)
for code in (*study.COINS, study.GOLD, study.TETHER):
    series = pd.Series(points[code]).sort_index()
    series.index = pd.to_datetime(series.index, unit="s", utc=True).tz_convert(study.ZONE)
    prices[code] = series.reindex(hours, method="ffill", tolerance=pd.Timedelta("1h"))
study.FIRST = "2025-10-21"
found = study.study(prices.join(study.world_gold(hours[0], hours[-1]), how="outer"))
Path("rehearsal.bin").write_bytes(study.encrypt_report(os.environ["STUDY_PUBKEY"], json.dumps(found).encode()))
print("rehearsal on the learning days:", {name: part["openDays"] for name, part in found.items()})
