from __future__ import annotations

import json
from pathlib import Path

MAPPING = Path(__file__).resolve().parent / "car_brands.json"
KEYS = ("brand", "model")


def attached(groups: list[dict]) -> tuple[list[dict], dict, dict]:
    known, used, out = json.loads(MAPPING.read_text(encoding="utf-8")), set(), []
    for group in groups:
        rows = []
        for source in group["rows"]:
            entry = known["cars"].get(row_name(source), {})
            rows.append({**{key: value for key, value in source.items() if key not in KEYS}, **entry})
            used.update({entry["brand"]} if entry else ())
        out.append({**group, "rows": rows})
    brands = {key: value for key, value in known["brands"].items() if key in used}
    popular = {side: [key for key in keys if key in used] for side, keys in known["popular"].items()}
    return out, brands, popular


def row_name(row: dict) -> str:
    return row["name"]["fa"]
