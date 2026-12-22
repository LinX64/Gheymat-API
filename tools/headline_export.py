from __future__ import annotations

import argparse
import json
import os
import sys

import headline_log
from news_eval import CONFIDENCE_RANK, LABELS

TEXT_FIELDS = ("description", "summary_en", "summary_fa")


def usable(rows) -> tuple[list[dict], int, int]:
    kept, skipped, untexted = [], 0, 0
    for r in rows:
        if any(r.get(k) is None for k in TEXT_FIELDS):
            untexted += 1
        elif r.get("model_effect") not in LABELS or r.get("model_confidence") not in CONFIDENCE_RANK:
            skipped += 1
        else:
            kept.append(r)
    return kept, skipped, untexted


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Decrypt the headline log into a labels template")
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--predictions", required=True)
    args = ap.parse_args(argv)
    master = headline_log.master_key(os.environ)
    if master is None:
        print("error: GHEYMAT_PAYLOAD_KEY missing or invalid", file=sys.stderr)
        return 2
    try:
        rows = headline_log.read_rows(args.state_dir, headline_log.derive(master))
    except (headline_log.LogError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    kept, skipped, untexted = usable(rows)
    preds = []
    with open(args.out, "w", encoding="utf-8") as fh:
        for r in kept:
            fh.write(json.dumps({"id": r.get("id"), "title": r.get("title"), "category": r.get("category"),
                                 **{k: r[k] for k in TEXT_FIELDS}, "effect": ""},
                                ensure_ascii=False) + "\n")
            preds.append({"id": r["id"], "effect": r["model_effect"], "confidence": r["model_confidence"]})
    with open(args.predictions, "w", encoding="utf-8") as fh:
        for p in preds:
            fh.write(json.dumps(p) + "\n")
    print(f"exported {len(preds)} rows, {len(preds)} predictions, {skipped} without a model effect, "
          f"{untexted} without text")
    return 0


if __name__ == "__main__":
    sys.exit(main())
