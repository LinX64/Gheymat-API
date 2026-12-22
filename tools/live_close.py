from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

FILE_NAME = "live-close.bin"
ENV_KEY = "GHEYMAT_PAYLOAD_KEY"
ENV_STATE = "GHEYMAT_STATE_DIR"
INFO = b"live-close"
MAX_DAYS = 1096

_warned = False


class StoreError(Exception):
    pass


def derive_key(env) -> tuple[bytes, ...] | None:
    import headline_log
    return headline_log.state_keys(env or {}, INFO) or None


def _price(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def _encrypt(key, data: dict) -> bytes:
    import headline_log
    return headline_log.seal(key, json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8"))


def _decrypt(key, raw: bytes) -> dict:
    import headline_log
    data = json.loads(headline_log.unseal(key, raw))
    if not isinstance(data, dict):
        raise StoreError("shape")
    for day, codes in data.items():
        if not isinstance(day, str) or not isinstance(codes, dict):
            raise StoreError("shape")
        if not all(isinstance(c, str) and _price(v) for c, v in codes.items()):
            raise StoreError("shape")
    return data


def _load(path: Path, key: bytes, log) -> tuple[dict | None, bool]:
    if not path.exists():
        return {}, False
    try:
        raw = path.read_bytes()
    except OSError:
        return None, False
    backup = path.with_name(path.name + ".corrupt")
    try:
        data = _decrypt(key, raw)
    except Exception:
        pass
    else:
        try:
            older = _decrypt(key, backup.read_bytes())
        except Exception:
            return data, False
        for day, codes in older.items():
            data[day] = {**data.get(day, {}), **codes}
        return data, True
    if backup.exists():
        try:
            return _decrypt(key, backup.read_bytes()), True
        except Exception:
            log("live-close: unreadable, skipped")
            return None, False
    try:
        with open(backup, "xb") as fh:
            fh.write(raw)
    except OSError:
        log("live-close: unreadable, skipped")
        return None, False
    log("live-close: unreadable, starting empty")
    return {}, False


def _write_atomic(path: Path, key: bytes, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".bin")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(_encrypt(key, data))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _current(path: Path, key) -> bool:
    import headline_log
    try:
        return headline_log.is_current(key, path.read_bytes())
    except OSError:
        return False


def record(directory, day, prices, key, log=print) -> bool:
    if key is None or not isinstance(day, str) or not day or not isinstance(prices, dict):
        return False
    fresh = {c: float(v) for c, v in prices.items() if isinstance(c, str) and c and _price(v)}
    if not fresh:
        return False
    path = Path(directory) / FILE_NAME
    data, restored = _load(path, key, log)
    if data is None:
        return False
    loaded = len(data)
    current = data.get(day, {})
    merged = dict(current)
    merged.update(fresh)
    if day in data and merged == current and not restored and _current(path, key):
        return False
    data[day] = merged
    if len(data) > MAX_DAYS:
        drop = sorted(data)[:len(data) - MAX_DAYS]
        if day in drop:
            return False
        for old in drop:
            del data[old]
    if len(data) < loaded:
        return False
    _write_atomic(path, key, data)
    if restored:
        try:
            path.with_name(path.name + ".corrupt").unlink(missing_ok=True)
        except OSError:
            pass
    return True


def read(directory, key) -> dict:
    if key is None:
        return {}
    try:
        return _decrypt(key, (Path(directory) / FILE_NAME).read_bytes())
    except Exception:
        return {}


def day_hook(env, now, live_prices, log=print) -> bool:
    global _warned
    try:
        state_dir = (env or {}).get(ENV_STATE)
        if not state_dir:
            return False
        key = derive_key(env)
        if key is None:
            if not _warned:
                _warned = True
                log("live-close: off (no key)")
            return False
        import gheymat_ai
        day = gheymat_ai.default_today(now).isoformat()
        return record(state_dir, day, dict(live_prices or {}), key, log)
    except Exception:
        return False
