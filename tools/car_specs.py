from __future__ import annotations

import json
from pathlib import Path

MAPPING = Path(__file__).resolve().parent / "car_specs.json"


def attached(groups: list[dict]) -> tuple[list[dict], list[dict]]:
    known = json.loads(MAPPING.read_text(encoding="utf-8"))
    sources, out = set(), []
    for group in groups:
        rows = []
        for source in group["rows"]:
            row = {key: value for key, value in source.items() if key != "specs"}
            entry = known["names"].get(row["name"]["fa"])
            if entry:
                sources.add(entry["source"])
                row["specs"] = entry["specs"]
            rows.append(row)
        out.append({**group, "rows": rows})
    return out, [c for c in known["credit"] if any(s.startswith(c["url"]) for s in sources)]
