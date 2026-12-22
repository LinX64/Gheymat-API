from __future__ import annotations

import base64
import binascii
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

FILE_NAME = "headline-log.jsonl"
MAX_ROWS = 2000
INFO = b"headline-log"
NONCE_LEN = 12
KEY_LEN = 32
STATE_ENV = "GHEYMAT_STATE_KEY"
PAYLOAD_ENV = "GHEYMAT_PAYLOAD_KEY"
FIELDS = ("id", "first_seen", "title", "category", "model_effect", "model_confidence", "model", "ranking_version",
          "description", "summary_en", "summary_fa")


class LogError(Exception):
    pass


def _raw_key(text) -> bytes | None:
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None
    return raw if len(raw) == KEY_LEN else None


def master_key(env=None) -> bytes | None:
    env = os.environ if env is None else env
    return _raw_key(env.get(PAYLOAD_ENV) or "")


def derive(master: bytes, info: bytes = INFO) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_LEN, salt=None, info=info).derive(master)


def state_keys(env=None, info: bytes = INFO) -> tuple[bytes, ...]:
    env = os.environ if env is None else env
    text = (env.get(STATE_ENV) or "").strip()
    new = _raw_key(text)
    if text and new is None:
        return ()
    return tuple(derive(m, info) for m in (new, master_key(env)) if m)


def _ring(key) -> tuple[bytes, ...]:
    return (key,) if isinstance(key, bytes) else tuple(key)


def seal(key, plain: bytes) -> bytes:
    nonce = os.urandom(NONCE_LEN)
    return base64.b64encode(nonce + AESGCM(_ring(key)[0]).encrypt(nonce, plain, None))


def unseal(key, text) -> bytes:
    blob = base64.b64decode(text.strip(), validate=True)
    if len(blob) <= NONCE_LEN:
        raise ValueError("short")
    for candidate in _ring(key):
        try:
            return AESGCM(candidate).decrypt(blob[:NONCE_LEN], blob[NONCE_LEN:], None)
        except InvalidTag:
            pass
    raise InvalidTag()


def is_current(key, text) -> bool:
    try:
        unseal(_ring(key)[0], text)
    except (binascii.Error, ValueError, InvalidTag):
        return False
    return True


def read_sealed(path, key):
    try:
        return json.loads(unseal(key, Path(path).read_bytes()))
    except (binascii.Error, ValueError, InvalidTag) as e:
        raise LogError("wrong key or corrupt file") from e


def write_sealed(path, key, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".bin")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(seal(key, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def log_path(state_dir) -> Path:
    return Path(state_dir) / FILE_NAME


def encrypt_row(key, row: dict) -> str:
    return seal(key, json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).decode("ascii")


def decrypt_row(key, line: str) -> dict:
    try:
        obj = json.loads(unseal(key, line))
    except (binascii.Error, ValueError, InvalidTag) as e:
        raise LogError("wrong key or corrupt line") from e
    if not isinstance(obj, dict):
        raise LogError("wrong key or corrupt line")
    return obj


def aside_path(state_dir) -> Path:
    path = log_path(state_dir)
    return path.with_name(path.name + ".unreadable")


def read_rows(state_dir, key: bytes, path: Path | None = None) -> list[dict]:
    path = path or log_path(state_dir)
    if not path.exists():
        return []
    try:
        text = path.read_bytes().decode("ascii")
    except UnicodeDecodeError as e:
        raise LogError("wrong key or corrupt line") from e
    return [decrypt_row(key, line) for line in text.splitlines() if line.strip()]


def append(state_dir, rows: list[dict], key: bytes, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    kept = read_rows(state_dir, key)
    aside = aside_path(state_dir)
    try:
        older = read_rows(state_dir, key, aside)
    except (LogError, OSError):
        older = []
    if older:
        known = {r.get("id") for r in older}
        kept = older + [r for r in kept if r.get("id") not in known]
    seen = {r.get("id") for r in kept}
    for row in rows:
        if row.get("id") in seen:
            continue
        seen.add(row["id"])
        kept.append({**{k: row.get(k) for k in FIELDS}, "first_seen": row.get("first_seen") or stamp})
    kept = kept[-MAX_ROWS:]
    path = log_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(encrypt_row(key, r) + "\n" for r in kept), encoding="ascii")
    os.replace(tmp, path)
    if older:
        aside.unlink(missing_ok=True)
    return kept


_warned = False


def collect(rows: list[dict], env=None, now: datetime | None = None, log=print) -> None:
    global _warned
    env = os.environ if env is None else env
    try:
        state_dir = env.get("GHEYMAT_STATE_DIR", "")
        if not state_dir or not rows:
            return
        keys = state_keys(env)
        if not keys:
            if not _warned:
                _warned = True
                log("Headline log: off (no key)")
            return
        try:
            kept = append(state_dir, rows, keys, now)
        except LogError:
            os.replace(log_path(state_dir), aside_path(state_dir))
            kept = append(state_dir, rows, keys, now)
        log(f"Headline log: {len(kept)} rows since {str(kept[0]['first_seen'])[:10]}")
    except Exception as e:
        log(f"Headline log: skipped ({type(e).__name__})")
