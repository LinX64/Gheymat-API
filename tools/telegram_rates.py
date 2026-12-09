import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import telegram_channel

STATE_FILE = "telegram-rates.json"
MIN_GAP_SECONDS = 290
TEHRAN = timezone(timedelta(hours=3, minutes=30))
CODES = (
    ("usd", "💵 دلار"),
    ("gram", "🔸 طلای ۱۸ عیار (گرم)"),
    ("emami", "🌖 سکه امامی"),
)
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")

PITCHES = [
    "دلار و سکه رو دیدی؟ 👀 بقیه ارزها، طلا، سکه‌های دیگه و ارز دیجیتال هم تو اپ «قیمت» هست. دانلودش کن، رایگانه.",
    "پرو که بگیری، تو تب «بپرس» هر سؤالی درباره دلار، طلا و سکه داری می‌تونی بپرسی و جواب کوتاه و سرراست می‌گیری 🙌",
    "کنجکاوی دلار چند سال پیش چی بود؟ 🤔 تو اپ «قیمت» نمودار دلار و ارزهای اصلی رو تا ۱۳۹۷ ببین و روندشو یه نگاه بفهم.",
    "پرو یه خلاصه‌ی خبرهای بازار هم بهت می‌ده و هر خبر یه خط فارسی کوتاه داره 📰 پرو رو امتحان کن.",
    "یه ویجت «قیمت» بذار رو صفحه اصلی یا قفل گوشیت؛ بدون باز کردن اپ، نرخ‌ها جلوی چشمته 📱",
    "می‌خوای بدونی هفته‌ی بعد دلار احتمالاً کجا می‌ره؟ 🤔 پرو یه بازه‌ی پیش‌بینی هفتگی می‌ده؛ فقط برای دانستنه، نه تصمیم‌گیری.",
    "اپل واچ داری؟ ⌚️ «قیمت» رو مچتم هست. دانلودش کن و هر وقت خواستی یه نگاه بنداز.",
    "خبرهای بازار دیگه لازم نیست یکی‌یکی بخونی. پرو خلاصه‌شون رو کنار هم می‌ذاره، با «خلاصه‌ی امروز» که یه نگاه سریع به بازار بهت می‌ده ☕️",
    "اینترنت قطع شد؟ 😬 آخرین قیمت‌هایی که دیدی تو اپ می‌مونه. «قیمت» تبلیغ نداره و ثبت‌نام هم لازم نیست؛ دانلودش کن.",
    "تو پرو خبرهای مهم رو روی خود نمودار هم می‌بینی 📈 یه نگاه بنداز ببین کجاها قیمت تکون خورده.",
    "می‌خوای بدونی ارز دیجیتال و سکه‌ها چطور رفتن؟ 📈 تو اپ «قیمت» نمودارشون هست. دانلود کن و ببین.",
    "ارزهایی که زیاد چک می‌کنی رو بذار تو علاقه‌مندی‌ها 📌 هر وقت سر زدی، همون بالا منتظرته. «قیمت» رو دانلود کن.",
]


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


def build_message(values, now, pitch_index=0, observed_at=None):
    lines = [f"{label}: {_money(values[code])}" for code, label in CODES]
    shown = _observed(observed_at, now) if observed_at else now
    lines.append(_persian("🕒 ساعت " + shown.astimezone(TEHRAN).strftime("%H:%M")))
    pitch = PITCHES[pitch_index % len(PITCHES)]
    return "\n".join(lines) + "\n\n" + pitch + "\n\n" + telegram_channel.links_block()


def _default_send(text):
    return telegram_channel.call(
        "sendMessage",
        {
            "chat_id": telegram_channel.CHANNEL,
            "text": text,
            "disable_notification": True,
            "link_preview_options": {"is_disabled": True},
        },
        timeout=10,
    )


def _save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, json.dumps(state, separators=(",", ":"), sort_keys=True))


def _index(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def run(env, state_dir, rates, now, log=print, send=None, observed_at=None) -> bool:
    try:
        if not (env or {}).get("TELEGRAM_BOT_TOKEN"):
            return False
        values = _values(rates)
        if values is None:
            return False
        path = Path(state_dir) / STATE_FILE if state_dir else None
        last = _load(path) if path is not None else {}
        if last.get("values") == values:
            return False
        at = last.get("at")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and now.timestamp() - at < MIN_GAP_SECONDS:
            return False
        pitch = _index(last.get("pitch"))
        stamp = int(now.timestamp())
        if path is not None:
            _save(path, {"at": stamp, "values": values, "pitch": (pitch + 1) % len(PITCHES)})
        try:
            (send or _default_send)(build_message(values, now, pitch, observed_at))
        except Exception:
            if path is not None:
                _save(path, {"at": stamp, "values": last.get("values"), "pitch": pitch})
            raise
        log("telegram-rates: posted")
        return True
    except Exception as e:
        log(f"telegram-rates: skipped ({type(e).__name__})")
        return False
