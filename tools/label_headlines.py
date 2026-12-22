#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

LABELS = ("usd_up", "usd_down", "gold_up", "gold_down", "coins_up", "coins_down", "neutral", "unclear")


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main(argv=None, read=input, show=print) -> int:
    ap = argparse.ArgumentParser(description="Label headlines one at a time; rerun to resume.")
    ap.add_argument("template")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    out = Path(args.out)
    done = {r["id"] for r in _rows(out)} if out.exists() else set()
    todo = [r for r in _rows(Path(args.template)) if r["id"] not in done]
    menu = "  ".join(f"{n}={label}" for n, label in enumerate(LABELS, 1))
    keys = {str(n): label for n, label in enumerate(LABELS, 1)}
    for number, row in enumerate(todo, 1):
        show(f"\n[{number}/{len(todo)}] {row['title']}\n{row.get('description') or ''}\n{menu}  q=quit")
        choice = ""
        while choice not in keys:
            try:
                choice = read("> ").strip()
            except (EOFError, KeyboardInterrupt):
                return 0
            if choice == "q":
                return 0
        with out.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({**row, "effect": keys[choice]}, ensure_ascii=False) + "\n")
    show("all rows labelled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
