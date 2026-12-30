#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import car_photos
import flags
import site_versions
import verify_sealed
from gheymat_seal import EnvelopeError, MAX_STATE_BYTES, Sealer, finite, open_envelope
from times import iso

ROOT_ONLY = ("health",)
DROP = (".git", ".nojekyll", "_headers", "versions.json", "archive")


def read_sealed(src: Path, logical: str, sealer: Sealer):
    path = src / sealer.opaque_path(logical)
    try:
        text = path.read_text(encoding="utf-8")
        if len(text) > MAX_STATE_BYTES:
            return None
        envelope = json.loads(text)
        doc = open_envelope(envelope, sealer.payload_key, sealer.signing_key.public_key(), logical,
                            max_age=None, max_future=None)
        return finite(doc), int(envelope["issued"])
    except (OSError, ValueError, TypeError, KeyError, EnvelopeError):
        return None


def check_paths(src: Path, out: Path) -> None:
    src, out = src.resolve(), out.resolve()
    if not src.is_dir():
        raise SystemExit("assemble_site: source directory not found")
    if out == src or src in out.parents or out in src.parents:
        raise SystemExit("assemble_site: output must be separate from the source (not equal, inside or containing it)")


def clear_output(out: Path) -> None:
    if not out.exists():
        return
    if out.is_symlink() or not out.is_dir():
        raise SystemExit("assemble_site: output exists and is not a directory")
    if any(out.iterdir()) and not (out / "versions.json").is_file():
        raise SystemExit("assemble_site: output is not empty and is not an earlier site; refusing to delete it")
    shutil.rmtree(out)


def copy_documents(src: Path, target: Path, names: list[str]) -> int:
    files = [src / "d" / name for name in names]
    found = [file for file in files if file.is_file()]
    for file in found:
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target / file.name)
    return len(found)


def derive_documents(out: Path, vid: str, source: str, rels: list[str], sealer: Sealer, log) -> int:
    transform = site_versions.transform_for(vid)
    target = out / vid / "d"
    written = 0
    for rel in rels:
        logical = f"{vid}/{rel}"
        got = read_sealed(out / source, f"{source}/{rel}", sealer)
        if got is None:
            if rel in ("ai/news", "ai/news-archive", "ai/brief", "ai/clearing"):
                log(f"{vid}: {rel} not available, skipped")
            continue
        doc, issued = got
        sealed = sealer.seal(logical, transform(logical, doc), issued=issued)
        target.mkdir(parents=True, exist_ok=True)
        (target / Path(sealer.opaque_path(logical)).name).write_text(
            json.dumps(sealed, separators=(",", ":")), encoding="utf-8")
        written += 1
    return written


def assemble(src: Path, out: Path, sealer: Sealer, registry: list[dict] | None = None, now_iso: str | None = None,
             log=print) -> dict:
    registry = site_versions.VERSIONS if registry is None else registry
    site_versions.validate(registry)
    check_paths(src, out)
    if verify_sealed.has_symlink(src):
        raise SystemExit("assemble_site: source contains a symbolic link")
    clear_output(out)
    shutil.copytree(src, out, symlinks=True, ignore=shutil.ignore_patterns(*DROP))
    car_photos.copy_to(out)
    flags.copy_to(out)
    codes = verify_sealed.all_codes()
    counts: dict[str, int] = {}
    claimed = {Path(sealer.opaque_path(p)).name for p in ROOT_ONLY}
    for v in registry:
        vid, source = v["id"], v.get("derivesFrom")
        rels = verify_sealed.relative_logicals(v["docs"], codes)
        if source is None:
            names = [Path(sealer.opaque_path(f"{vid}/{rel}")).name for rel in rels]
            claimed.update(names)
            counts[vid] = copy_documents(src, out / vid / "d", names)
        else:
            counts[vid] = derive_documents(out, vid, source, rels, sealer, log)
        had = counts[source] > 0 if source else (src / "d").is_dir() and any((src / "d").iterdir())
        if had and counts[vid] == 0 and v["docs"]:
            raise SystemExit(f"assemble_site: {vid} expects documents but none were written")
    root_d = src / "d"
    orphans = [f for f in root_d.iterdir() if f.is_file() and f.name not in claimed] if root_d.is_dir() else []
    now_iso = now_iso or iso(datetime.now(UTC))
    (out / "versions.json").write_text(
        json.dumps(site_versions.registry_document(now_iso, registry), separators=(",", ":")), encoding="utf-8")
    (out / "_headers").write_text(site_versions.headers_text(registry), encoding="utf-8")
    return {"counts": counts, "orphans": len(orphans)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Assemble the versioned static site from a publisher output directory.")
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    src, out = Path(args.src), Path(args.out)
    check_paths(src, out)
    try:
        sealer = Sealer.from_env()
    except (EnvelopeError, ValueError, SystemExit):
        sealer = None
    if sealer is None:
        print("assemble_site: GHEYMAT_PAYLOAD_KEY / GHEYMAT_SIGNING_KEY missing or invalid", file=sys.stderr)
        return 2
    result = assemble(src, out, sealer)
    counts = result["counts"]
    print("assemble_site: " + ", ".join(f"{k} {n} files" for k, n in counts.items())
          + f"; legacy files left at root: {result['orphans']}")
    first = site_versions.VERSIONS[0]["id"]
    if not (out / first / "d" / Path(sealer.opaque_path(f"{first}/latest")).name).is_file():
        print(f"assemble_site: {first}/latest is missing", file=sys.stderr)
        return 3
    try:
        import price_story
        latest, _ = read_sealed(out / first, f"{first}/latest", sealer)
        price_story.write(out, latest, datetime.now(UTC))
    except Exception as e:
        print(f"assemble_site: price story skipped ({type(e).__name__})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
