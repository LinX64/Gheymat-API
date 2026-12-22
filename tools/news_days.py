from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import headline_log
import news_icons
from gheymat_seal import MAX_ENVELOPE_BYTES

LOGICAL = "v1/ai/news-archive"
NAME = "news_days"
SEALED_FILE = "news_days.bin"
INFO = b"news-days"
RETENTION_DAYS = 400
MAX_PER_DAY = 40
MAX_SEALED_BYTES = MAX_ENVELOPE_BYTES - 64 * 1024
SEAL_OVERHEAD = 1024
ICON_HEADROOM = 32 * 1024
ICON_ROOM = 96 * 1024
EFFECTS = ("usd_up", "usd_down", "gold_up", "gold_down", "coins_up", "coins_down", "neutral")
TEXT_FIELDS = ("url", "source", "title", "lang", "en", "fa")
FIELDS = ("id", "url", "source", "publishedAt", "title", "lang", "en", "fa", "effect", "tagger")
TEHRAN = timezone(timedelta(hours=3, minutes=30))


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day_key(published) -> str | None:
    if not isinstance(published, str):
        return None
    try:
        moment = datetime.fromisoformat(published.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(TEHRAN).date().isoformat()


def clean_item(raw) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not raw["id"]:
        return None
    if day_key(raw.get("publishedAt")) is None:
        return None
    if any(not isinstance(raw.get(k), str) for k in TEXT_FIELDS):
        return None
    if raw.get("effect") is not None and raw["effect"] not in EFFECTS:
        return None
    return {**{k: raw.get(k) for k in FIELDS}, **({"stateMedia": True} if raw.get("stateMedia") is True else {})}


def sealed_size(doc: dict) -> int:
    plain = len(json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    return plain * 4 // 3 + SEAL_OVERHEAD


def merge(days: dict[str, list[dict]], items) -> dict[str, list[dict]]:
    seen = {i["id"] for rows in days.values() for i in rows}
    out = {d: list(rows) for d, rows in days.items()}
    for raw in items or []:
        item = clean_item(raw)
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        out.setdefault(day_key(item["publishedAt"]), []).append(item)
    return out


def build(days: dict[str, list[dict]], now: datetime, generated_at: str) -> dict:
    floor = (now.astimezone(TEHRAN).date() - timedelta(days=RETENTION_DAYS)).isoformat()
    ordered = []
    for day in sorted(days, reverse=True):
        if day < floor:
            continue
        rows = sorted(days[day], key=lambda i: (i["publishedAt"], i["id"]), reverse=True)[:MAX_PER_DAY]
        if rows:
            ordered.append({"day": day, "items": rows})
    doc = {"generatedAt": generated_at, "retentionDays": RETENTION_DAYS, "days": ordered}
    while len(doc["days"]) > 1 and sealed_size(doc) > MAX_SEALED_BYTES:
        doc["days"].pop()
    return doc


def with_icons(doc: dict, cache: dict) -> dict:
    room = min(ICON_ROOM, (MAX_SEALED_BYTES + ICON_HEADROOM - sealed_size(doc)) * 3 // 4)
    flat, icons = news_icons.attach([i for d in doc["days"] for i in d["items"]], cache, room)
    if not icons:
        return doc
    rows = iter(flat)
    days = [{"day": d["day"], "items": [next(rows) for _ in d["items"]]} for d in doc["days"]]
    return {**doc, "days": days, "icons": icons}


def days_of(doc) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    rows = doc.get("days") if isinstance(doc, dict) else None
    for entry in rows if isinstance(rows, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("day"), str) and isinstance(entry.get("items"), list):
            items = [i for i in map(clean_item, entry["items"]) if i is not None]
            if items:
                out[entry["day"]] = items
    return out


def read_sealed_records(path: Path, keys, log) -> list[dict]:
    if not keys or not path.is_file():
        return []
    try:
        records = headline_log.read_sealed(path, keys)
        return [r for r in records if isinstance(r, dict) and isinstance(r.get("date"), str)]
    except (headline_log.LogError, TypeError):
        os.replace(path, path.with_name(f"{path.name}.{os.urandom(4).hex()}.unreadable"))
        log("ai: news archive state unreadable, kept aside")
        return []


def update(write_doc, load_doc, state_dir, news_doc, now: datetime, log=print, store=None,
           env=None) -> dict | None:
    try:
        if store is None:
            import archive_store as store
        previous = load_doc(LOGICAL)
        keys = headline_log.state_keys(env, INFO)
        sealed = Path(state_dir or "") / store.ARCHIVE_DIR / SEALED_FILE
        legacy = sealed.with_name(f"{NAME}.json")
        kept = read_sealed_records(sealed, keys, log) if state_dir else []
        stored = {r["date"]: r["items"] for r in kept if isinstance(r.get("items"), list)}
        saved = [i for rows in stored.values() for i in rows]
        if state_dir:
            saved += [i for r in store.load(state_dir, NAME, log) if isinstance(r.get("items"), list)
                      for i in r["items"]]
        carried = [i for rows in days_of(previous).values() for i in rows]
        base = merge(merge({}, saved), carried)
        items = news_doc.get("items") if isinstance(news_doc, dict) else None
        merged = merge(base, items)
        stamp = _iso(now)
        doc = build(merged, now, stamp)
        out = with_icons(doc, news_icons.load(state_dir))
        if isinstance(previous, dict) and previous.get("generatedAt") and all(
                previous.get(k) == out.get(k) for k in ("days", "icons")):
            out["generatedAt"] = previous["generatedAt"]
        write_doc(LOGICAL, out)
        if state_dir and keys:
            records = [{"date": d["day"], "items": d["items"]} for d in sorted(doc["days"], key=lambda d: d["day"])]
            if (records != [{"date": k, "items": v} for k, v in sorted(stored.items())] or not sealed.is_file()
                    or not headline_log.is_current(keys, sealed.read_bytes())):
                headline_log.write_sealed(sealed, keys, records)
            legacy.unlink(missing_ok=True)
        return out
    except Exception as e:
        log(f"ai: news archive skipped: {type(e).__name__}")
        return None
