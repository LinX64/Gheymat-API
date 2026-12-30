from __future__ import annotations

import shutil
from pathlib import Path

FOLDER = Path(__file__).resolve().parent / "flags"
PUBLIC = "icons/flags"


def copy_to(site: Path) -> None:
    for version in FOLDER.iterdir():
        if version.name.isdigit():
            shutil.copytree(version, site / PUBLIC / version.name, dirs_exist_ok=True)
