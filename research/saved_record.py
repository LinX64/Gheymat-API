from __future__ import annotations

import json
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

TIP = "17f278ff348718bfc8b2a1b8260a0b8b11811d67"
FILES = ("api/latest.json", "api/history/1w.json", "api/history/1m.json", "api/history/1y.json",
         "api/history/all.json")
CODES = ("usdt", "gram", "emami", "azadi", "half", "quarter", "gerami")
FIRST_YEAR = 2020
MIDNIGHT = "T00:00:00Z"


def git(folder: Path, *args: str, text: str | None = None) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], input=text, capture_output=True, text=True,
                          check=True).stdout


def add(found: dict, raw: bytes, saved: int) -> None:
    try:
        doc = json.loads(raw)
    except ValueError:
        return
    if isinstance(doc, dict):
        doc = [doc]
    for item in doc:
        code = item.get("ab")
        if code not in CODES:
            continue
        for point in item.get("ps") or []:
            price, stamp = point.get("sp") or point.get("bp"), point["ts"]
            if not price or int(stamp[:4]) < FIRST_YEAR:
                continue
            if stamp.endswith(MIDNIGHT):
                found["daily"].setdefault(code, {}).setdefault(stamp[:10], float(price))
            else:
                moment = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                found["points"].setdefault(code, {}).setdefault(moment, float(price))
                found["saved"].setdefault(code, {}).setdefault(moment, saved)


def versions(log: str) -> dict[str, int]:
    rows, stamp = [], 0
    for line in log.splitlines():
        if line.startswith("@"):
            stamp = int(line[1:])
        elif line.startswith(":"):
            blob = line.split()[3]
            if set(blob) != {"0"}:
                rows.append((stamp, blob))
    first: dict = {}
    for saved, blob in sorted(rows, key=lambda row: row[0]):
        first.setdefault(blob, saved)
    return first


def blobs(folder: Path, names: list[str]):
    listing = folder / "names"
    listing.write_text("\n".join(names) + "\n", encoding="utf-8")
    with listing.open("rb") as source, subprocess.Popen(["git", "-C", str(folder), "cat-file", "--batch"],
                                                        stdin=source, stdout=subprocess.PIPE) as reader:
        for name in names:
            head = reader.stdout.readline().split()
            if len(head) != 3 or head[0].decode() != name:
                raise RuntimeError("record")
            yield reader.stdout.read(int(head[2]))
            reader.stdout.read(1)


def load(repository: str) -> dict:
    found: dict = {"daily": {}, "points": {}, "saved": {}}
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        git(folder, "init", "-q", "--bare")
        git(folder, "remote", "add", "origin", f"https://github.com/{repository}")
        git(folder, "fetch", "-q", "--no-tags", "--filter=blob:none", "origin", TIP)
        names = versions(git(folder, "log", "--full-history", "--reverse", "--raw", "--no-abbrev", "--no-renames",
                             "--format=@%ct", TIP, "--", *FILES))
        git(folder, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "--no-tags", "--no-write-fetch-head",
            "--filter=blob:none", "--stdin", "origin", text="\n".join(names) + "\n")
        for saved, raw in zip(names.values(), blobs(folder, list(names))):
            add(found, raw, saved)
    return found
