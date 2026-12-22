import html
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import telegram_channel

STATE_FILE = "telegram-rates.json"
MIN_GAP_SECONDS = 6 * 60 * 60
TEHRAN = timezone(timedelta(hours=3, minutes=30))
CODES = (
    ("usd", "💵 دلار"),
    ("gram", "🔸 طلای ۱۸ عیار (گرم)"),
    ("emami", "🌖 سکه امامی"),
)
DRIFT_CODES = {"gram": 0.005}
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _value(rate):
    for key in ("sell", "price"):
        v = rate.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return int(round(v))
    return None


def _values(rates):
    by_code = {r.get("code"): r for r in rates or [] if isinstance(r, dict)}
    out = {}
    for code, _ in CODES:
        v = _value(by_code.get(code) or {})
        if v is None:
            return None
        out[code] = v
    return out


def _persian(text):
    return text.translate(PERSIAN_DIGITS)


def _money(value):
    return _persian(f"{value:,}").replace(",", "٬") + " تومن"


def _observed(observed_at, now):
    try:
        moment = datetime.fromisoformat(str(observed_at).replace("Z", "+00:00"))
    except ValueError:
        return now
    return moment if moment.tzinfo else now


def build_message(values, now, observed_at=None):
    lines = [f"{html.escape(label)}: <b>{html.escape(_money(values[code]))}</b>" for code, label in CODES]
    shown = _observed(observed_at, now) if observed_at else now
    lines.append(html.escape(_persian("🕒 ساعت " + shown.astimezone(TEHRAN).strftime("%H:%M"))))
    text = "\n".join(lines) + "\n\n" + html.escape(telegram_channel.footer("#قیمت"))
    return {"text": text, "buttons": []}


def _changed(last, values):
    if not isinstance(last, dict):
        return True
    for code, _ in CODES:
        before = last.get(code)
        if not isinstance(before, int) or isinstance(before, bool) or before <= 0:
            return True
        step = DRIFT_CODES.get(code)
        if step is None:
            if values[code] != before:
                return True
        elif abs(values[code] - before) >= before * step:
            return True
    return False


def _default_send(post):
    return telegram_channel.send(post, notify=False, timeout=10)


def _save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, json.dumps(state, separators=(",", ":"), sort_keys=True))


def run(env, state_dir, rates, now, log=print, send=None, observed_at=None) -> bool:
    try:
        if not (env or {}).get("TELEGRAM_BOT_TOKEN"):
            return False
        values = _values(rates)
        if values is None:
            return False
        path = Path(state_dir) / STATE_FILE if state_dir else None
        last = _load(path) if path is not None else {}
        if not _changed(last.get("values"), values):
            return False
        at = last.get("at")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and now.timestamp() - at < MIN_GAP_SECONDS:
            return False
        stamp = int(now.timestamp())
        if path is not None:
            _save(path, {"at": stamp, "values": values})
        try:
            (send or _default_send)(build_message(values, now, observed_at))
        except Exception:
            if path is not None:
                _save(path, {"at": stamp, "values": last.get("values")})
            raise
        log("telegram-rates: posted")
        return True
    except Exception as e:
        log(f"telegram-rates: skipped ({type(e).__name__})")
        return False
