from __future__ import annotations

import json
from pathlib import Path

MAPPING = Path(__file__).resolve().parent / "car_types.json"
KEYS = ("body", "fuel")


def attached(groups: list[dict]) -> list[dict]:
    known, out = json.loads(MAPPING.read_text(encoding="utf-8")), []
    for group in groups:
        rows = []
        for source in group["rows"]:
            row = {key: value for key, value in source.items() if key not in KEYS}
            rows.append({**row, **known.get(row["name"]["fa"], {})})
        out.append({**group, "rows": rows})
    return out
