from __future__ import annotations

import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAPPING = HERE / "car_photos.json"
FOLDER = HERE / "car_photos"
PUBLIC = "photos/cars"
CREDIT = ("author", "licence", "licenceUrl", "source")


def mapping() -> dict:
    return json.loads(MAPPING.read_text(encoding="utf-8"))


def attached(groups: list[dict]) -> tuple[list[dict], dict]:
    known, used, out = mapping(), {}, []
    for group in groups:
        rows = []
        for source in group["rows"]:
            row = {key: value for key, value in source.items() if key != "photo"}
            slug = known["names"].get(row["name"]["fa"])
            if slug:
                photo, extra = known["photos"][slug], {}
            else:
                slug = f"drawing-{row.get('body')}"
                slug = slug if slug in known["drawings"] else "drawing-suv"
                photo, extra = known["drawings"][slug], {"drawing": True}
            used[slug] = {"path": f"/{PUBLIC}/{photo['file']}", **{key: photo[key] for key in CREDIT}, **extra}
            row["photo"] = slug
            rows.append(row)
        out.append({**group, "rows": rows})
    return out, used


def copy_to(site: Path) -> None:
    shutil.copytree(FOLDER, site / PUBLIC, dirs_exist_ok=True)
