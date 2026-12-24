from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from times import STAMP

LOGICAL = "v1/messages"
SOURCE = Path(__file__).resolve().parent / "messages.json"
KINDS = ("offer", "new", "notice")
LANGUAGES = {"en", "fa"}
REQUIRED = {"id", "kind", "publishedAt", "title", "body"}
ALLOWED = REQUIRED | {"expiresAt"}


def _text(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("messages: empty text")
    return value


def _date(value) -> str:
    datetime.strptime(_text(value), STAMP)
    return value


def _localized(value) -> dict:
    if not isinstance(value, dict) or set(value) != LANGUAGES:
        raise ValueError("messages: needs en and fa")
    return {lang: _text(value[lang]) for lang in ("en", "fa")}


def _message(value) -> dict:
    if not isinstance(value, dict) or not REQUIRED <= set(value) <= ALLOWED:
        raise ValueError("messages: bad fields")
    if value["kind"] not in KINDS:
        raise ValueError("messages: unknown kind")
    out = {"id": _text(value["id"]), "kind": value["kind"], "publishedAt": _date(value["publishedAt"])}
    if "expiresAt" in value:
        out["expiresAt"] = _date(value["expiresAt"])
    out["title"] = _localized(value["title"])
    out["body"] = _localized(value["body"])
    return out


def build(source: dict) -> dict:
    if not isinstance(source, dict) or not isinstance(source.get("messages"), list):
        raise ValueError("messages: not a list")
    out = [_message(m) for m in source["messages"]]
    if len({m["id"] for m in out}) != len(out):
        raise ValueError("messages: duplicate id")
    return {"messages": out}


def publish(write_doc, log=print, path: Path = SOURCE) -> dict | None:
    try:
        doc = build(json.loads(path.read_text(encoding="utf-8")))
        write_doc(LOGICAL, doc)
        return doc
    except Exception as e:
        log(f"messages: skipped: {type(e).__name__}")
        return None
