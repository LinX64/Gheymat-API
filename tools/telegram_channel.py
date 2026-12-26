import datetime
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import endpoints

CHANNEL = os.environ.get("TELEGRAM_CHANNEL", "@gheymat_app_ai")
ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "telegram_icon.png")

IOS_SHORT = "https://apps.apple.com/app/id6823214886"
IOS_CAMPAIGN = "https://apps.apple.com/app/apple-store/id6823214886?pt=129247156&ct=telegram-channel&mt=8"
IOS_REVIEW = "https://apps.apple.com/app/id6823214886?action=write-review"
PLAY_SHORT = "https://play.google.com/store/apps/details?id=com.gheymat.app"
PLAY_CAMPAIGN = "https://play.google.com/store/apps/details?id=com.gheymat.app&referrer=utm_source%3Dtelegram-channel%26utm_campaign%3Dchannel"

WEBSITE = "https://gheymatapp.com"
ANNOUNCEMENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "telegram_announcement")

RELEASES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "telegram_releases.json")

DESCRIPTION_LIMIT = 255
MESSAGE_LIMIT = 4096
CAPTION_LIMIT = 1024
BUTTON_LIMIT = 64
PLATFORMS = {"ios": ["آیفون", "آیپد", "مک", "اپل واچ"], "android": ["اندروید"]}
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
TIP_TAG = "#ترفند"
RELEASE_TAG = "#نسخه_جدید"

POSTS = [
    ("هر نرخ با ساعتش 🕒", "دلار، یورو، طلا، سکه و کریپتو همه تو «قیمت» هست و کنار هر نرخ نوشته آخرین بار کی آپدیت شده. دیگه لازم نیست حدس بزنی قیمتی که می‌بینی مال کیه 👌"),
    ("دلار چند سال پیش چند بود؟ 🤔", "نمودار دلار و ارزهای اصلی تو «قیمت» تا ۱۳۹۷ عقب می‌ره. انگشتت رو روی نمودار بکش تا قیمت هر روزش رو ببینی 📈"),
    ("تبدیل در یک لحظه 💸", "تو تب تبدیل یه مبلغ آماده رو بزن، با کمتر و بیشتر جابه‌جاش کن یا عدد خودت رو تایپ کن؛ معادلش همون‌جا میاد."),
    ("ویجت رو صفحهٔ اصلی 📱", "یه ویجت «قیمت» بذار رو صفحهٔ اصلی یا صفحهٔ قفل گوشیت؛ دیگه لازم نیست هی اپ رو باز کنی."),
    ("رو مچت هم هست ⌚️", "اپل واچ داری؟ «قیمت» رو ساعتم هست؛ علاقه‌مندی‌هات و نمودارشون همیشه رو مچته."),
    ("نت قطع شد؟ 😬", "نگران نباش؛ آخرین قیمت‌هایی که گرفتی تو اپ می‌مونه و ساعتشم کنارش هست. وصل که شدی خودش تازه می‌شه."),
    ("بی‌تبلیغ، بی‌ثبت‌نام 🙌", "«قیمت» تبلیغ نداره و برای دیدن قیمت‌ها لازم نیست ثبت‌نام کنی. همین."),
    ("هشدار قیمت 🔔", "رو هر نرخ زنگوله رو بزن و یه سطح بذار؛ وقتی دلار یا طلا بهش رسید خبرت می‌کنیم. دیگه لازم نیست هر ساعت چک کنی."),
    ("علاقه‌مندی‌ها ⭐️", "ارزهایی که زیاد چکشون می‌کنی رو بزن به علاقه‌مندی‌ها که همیشه اول صفحه باشن."),
    ("از «قیمت» بپرس 🤖", "با پرو هر سؤالی دربارهٔ دلار و طلا و سکه داری بپرس. حتی لازم نیست تایپ کنی؛ یه موضوع رو بزن و جواب کوتاه و سرراست بگیر."),
    ("هفتهٔ پیش رو 🔮", "پیش‌بینی پرو محتمل‌ترین قیمت دلار برای هفتهٔ بعد و بازه‌ش رو نشون می‌ده، با کارنامهٔ هفته‌های قبل که ببینی چقدر درست درومده. تخمینه، نه توصیهٔ مالی."),
    ("خلاصهٔ امروز بازار ☕️", "زیر کارت دلار یه خلاصهٔ کوتاه از بازار امروز هست که هوش مصنوعی می‌نویسه؛ با پرو کاملش رو بخون."),
    ("حواله‌ت کی می‌شینه؟ 🏦", "ابزار ساعت حواله‌های بانکی تو پرو می‌گه چرخهٔ بعدی پایا کیه و ساتنا تا کی وقت داره، با یادآور قبل از بسته شدنش."),
    ("حباب سکه 🪙", "کنار هر سکه می‌بینی قیمتش چقدر بالاتر از طلای داخلشه. قبل از خرید سکه یه نگاه بنداز."),
    ("تومن یا ریال؟ 🔁", "هر کدوم که راحت‌تری؛ از تنظیمات واحد رو عوض کن. زبان اپ هم فارسی یا انگلیسیه، به انتخاب خودت."),
]

COMPARE_POST = """«قیمت» در مقایسه با مثقال، الان‌چند و چند 🔍
یه جدول کنار هم: برآورد هفتهٔ بعد با هوش مصنوعی، خلاصهٔ خبر، تاریخچه از ۱۳۹۷، ویجت، اپل واچ و مک، بدون تبلیغ.
👈 https://gheymatapp.com/fa/compare

Gheymat AI vs Mesghal, Alanchand and Chand 🔍
One side-by-side table: AI next-week estimate, news brief, history since 2018, widgets, Apple Watch and Mac, no ads.
👉 https://gheymatapp.com/compare"""

RATING_POST = ("«قیمت» به کارت اومده؟ 🙏", "یه نظر کوتاه بنویس که بقیه هم پیداش کنن. همین چند کلمه کلی کمک می‌کنه.")
SLOT_BY_WEEKDAY = {0: 0, 2: 1, 5: 2}


def android_live():
    return os.environ.get("TELEGRAM_ANDROID_LIVE", "").strip() == "1"


def devices(platforms):
    names = [name for p in platforms for name in PLATFORMS[p]]
    return names[0] if len(names) == 1 else "، ".join(names[:-1]) + " و " + names[-1]


def footer(tag):
    return f"{tag}\n📢 {CHANNEL}"


def html_post(title, lines, tag):
    body = "\n\n".join(html.escape(line) for line in lines)
    return f"<b>{html.escape(title)}</b>\n\n{body}\n\n{html.escape(footer(tag))}"


def button(text, url):
    return [{"text": text, "url": url}]


def download_buttons(android=None):
    rows = [button("🍎 دانلود برای آیفون، آیپد و مک", IOS_CAMPAIGN)]
    if android_live() if android is None else android:
        rows.append(button("🤖 دانلود برای اندروید", PLAY_CAMPAIGN))
    return rows


TITLE = "Gheymat AI | قیمت دلار، طلا و سکه"


def description():
    lines = [
        "دلار، طلا، سکه و کریپتو با ساعت آپدیت هر نرخ؛ بی‌تبلیغ. هشدار قیمت و دستیار هوش مصنوعی 🤖",
        "آیفون، آیپد، مک و واچ: " + IOS_SHORT,
    ]
    if android_live():
        lines.append("اندروید: " + PLAY_SHORT)
    lines.append("سایت: " + WEBSITE)
    return "\n".join(lines)


def welcome():
    text = html_post("دلار چرا رفت بالا؟ 🤔", [
        "اپ «قیمت» فقط عدد نشونت نمی‌ده، برات توضیحش هم می‌ده.",
        "💵 دلار، طلا، سکه و رمزارز با ساعت آپدیت هر نرخ\n"
        "🔔 هشدار وقتی قیمت به عددت رسید\n"
        "🤖 از هوش مصنوعی بپرس، ساده جواب بگیر\n"
        "📝 خلاصهٔ هر روز بازار تو یکی دو خط",
        "دانلود و دیدن قیمت‌ها رایگانه. امکانات هوش مصنوعی مال نسخهٔ پروئه؛ توصیهٔ مالی هم نیست.",
        "دانلود برای " + devices(["ios", "android"] if android_live() else ["ios"]) + " 👇",
    ], "#قیمت")
    return {"text": text, "buttons": download_buttons()}


def tip_post(post):
    title, body = post
    return {"text": html_post(title, [body], TIP_TAG), "buttons": download_buttons()}


def rating_post():
    title, body = RATING_POST
    rows = [button("⭐️ نظر در اپ استور", IOS_REVIEW)]
    if android_live():
        rows.append(button("⭐️ نظر در گوگل پلی", PLAY_SHORT))
    return {"text": html_post(title, [body], "#قیمت"), "buttons": rows}


def compare_post():
    return {"text": COMPARE_POST, "buttons": []}


def announcement(path=ANNOUNCEMENT):
    with open(path + ".txt", encoding="utf-8") as handle:
        caption = handle.read().strip()
    if not 0 < len(caption) <= CAPTION_LIMIT:
        raise SystemExit(f"announcement is {len(caption)} characters, limit {CAPTION_LIMIT}")
    with open(path + ".png", "rb") as handle:
        return caption, handle.read()


def send_announcement():
    caption, image = announcement()
    return call("sendPhoto", {"chat_id": CHANNEL, "caption": caption}, {"photo": ("gheymat.png", image)})


def load_releases(path=RELEASES):
    with open(path, encoding="utf-8") as handle:
        releases = json.load(handle)
    for release in releases:
        version = release.get("version", "")
        if not version or not all(part.isdigit() for part in version.split(".")):
            raise SystemExit(f"release version {version!r} is not like 1.9.0")
        platforms = release.get("platforms") or []
        if not platforms or any(p not in PLATFORMS for p in platforms):
            raise SystemExit(f"release {version}: platforms must be a non-empty subset of {sorted(PLATFORMS)}")
        release["announce_on"] = datetime.date.fromisoformat(release.get("announce_on", ""))
        notes = release.get("notes") or []
        if not notes or not all(isinstance(n, str) and n.strip() for n in notes):
            raise SystemExit(f"release {version}: notes must be a non-empty list of lines")
    return releases


def first_slot(day):
    while day.weekday() not in SLOT_BY_WEEKDAY:
        day += datetime.timedelta(days=1)
    return day


def due_release(today, releases):
    due = [r for r in releases if first_slot(r["announce_on"]) == today]
    return max(due, key=lambda r: tuple(int(p) for p in r["version"].split(".")), default=None)


def release_post(release):
    version = release["version"].translate(PERSIAN_DIGITS)
    where = devices(release["platforms"])
    notes = "\n".join("• " + html.escape(note) for note in release["notes"])
    text = (
        f"<b>🆕 نسخهٔ {version} «قیمت» اومد!</b>\n"
        f"برای {html.escape(where)}\n\n"
        f"<b>تازه‌ها:</b>\n{notes}\n\n"
        f"آپدیت کن و امتحانش کن 👇\n\n{html.escape(footer(RELEASE_TAG))}"
    )
    rows = []
    if "ios" in release["platforms"]:
        rows.append(button("🍎 آپدیت در اپ استور", IOS_CAMPAIGN))
    if "android" in release["platforms"]:
        rows.append(button("🤖 آپدیت در گوگل پلی", PLAY_CAMPAIGN))
    return {"text": text, "buttons": rows}


IOS_LOOKUP = endpoints.IOS_LOOKUP
PLAY_PAGE = endpoints.PLAY_PAGE
RELEASE_CHECK_HOUR = 9
NOTES_LIMIT = 12
PERSIAN = re.compile(r"[\u0600-\u06FF]")
LATIN = re.compile(r"[A-Za-z]")


class StoreError(Exception):
    pass


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (gheymat-telegram)"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError) as error:
        raise StoreError(f"{url.split('/')[2]}: {type(error).__name__}") from None


def persian_lines(text):
    lines = []
    for raw in re.split(r"<br\s*/?>|\n", text or ""):
        line = re.sub(r"<[^>]+>", "", html.unescape(raw)).strip().lstrip("•*-–· ").strip()
        if not line or (not lines and line.endswith(":")):
            continue
        if PERSIAN.search(line) and len(LATIN.findall(line)) <= len(PERSIAN.findall(line)):
            lines.append(line)
        elif lines:
            break
    return lines[:NOTES_LIMIT]


def parse_ios(payload):
    results = json.loads(payload).get("results") or []
    if not results:
        raise StoreError("App Store lookup returned no app")
    app = results[0]
    released = datetime.datetime.fromisoformat(app["currentVersionReleaseDate"].replace("Z", "+00:00"))
    return {"version": checked_version(app.get("version")), "released": released, "notes": persian_lines(app.get("releaseNotes"))}


VERSION = re.compile(r"\d+(\.\d+)+")


def checked_version(version):
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise StoreError(f"store version {version!r} is not like 1.9.0")
    return version


def dig(data, path):
    for key in path:
        data = data[key]
    return data


def play_field(app, index):
    if index < len(app) and not isinstance(app[index], dict):
        return app[index]
    if app and isinstance(app[-1], dict):
        return app[-1][str(index + 1)]
    raise LookupError(index)


def parse_play(page):
    for block in re.findall(r"AF_initDataCallback\(\{key: 'ds:5'[\s\S]*?data:([\s\S]*?), sideChannel: \{\}\}\);", page):
        try:
            app = dig(json.loads(block), [1, 2])
            version = dig(play_field(app, 140), [0, 0, 0])
            updated = dig(play_field(app, 145), [0, 1, 0])
        except (ValueError, LookupError, TypeError):
            continue
        try:
            notes = dig(play_field(app, 144), [1, 1])
        except (LookupError, TypeError):
            notes = ""
        released = datetime.datetime.fromtimestamp(int(updated), datetime.UTC)
        return {"version": checked_version(version), "released": released, "notes": persian_lines(notes)}
    raise StoreError("Google Play page has no version (page layout changed?)")


def store_releases():
    return parse_ios(fetch(f"{IOS_LOOKUP}&country=us&t={int(time.time())}")), parse_play(fetch(PLAY_PAGE))


def release_window(today):
    end = datetime.datetime.combine(today, datetime.time(RELEASE_CHECK_HOUR), datetime.UTC)
    return end - datetime.timedelta(days=1), end


def due_store_release(today, ios, android, known_versions):
    if ios["version"] != android["version"] or ios["version"] in known_versions:
        return None
    start, end = release_window(today)
    live_on_both = max(ios["released"], android["released"])
    if not start <= live_on_both < end:
        return None
    notes = ios["notes"] or android["notes"]
    if not notes:
        raise SystemExit(f"{ios['version']} is live on both stores but neither has Persian release notes")
    release = {"version": ios["version"], "platforms": ["ios", "android"], "notes": list(notes)}
    while len(release["notes"]) > 1 and len(release_post(release)["text"]) > MESSAGE_LIMIT:
        release["notes"].pop()
    return release


def post_index(today):
    slot = SLOT_BY_WEEKDAY.get(today.weekday(), 0)
    return (today.toordinal() // 7 * 3 + slot) % (len(POSTS) + 1)


def scheduled_post(today, releases=None):
    release = due_release(today, load_releases() if releases is None else releases)
    if release:
        return release_post(release)
    index = post_index(today)
    return rating_post() if index == len(POSTS) else tip_post(POSTS[index])


def all_posts():
    posts = {"welcome": welcome(), "rating": rating_post()}
    for i, post in enumerate(POSTS):
        posts[f"tip{i}"] = tip_post(post)
    for release in load_releases():
        posts["release " + release["version"]] = release_post(release)
    return posts


def check_lengths():
    texts = {"description": description()}
    if len(texts["description"]) > DESCRIPTION_LIMIT:
        raise SystemExit(f"description is {len(texts['description'])} characters, limit {DESCRIPTION_LIMIT}")
    for name, post in all_posts().items():
        if len(post["text"]) > MESSAGE_LIMIT:
            raise SystemExit(f"{name} is {len(post['text'])} characters, limit {MESSAGE_LIMIT}")
        for row in post["buttons"]:
            for b in row:
                if len(b["text"].encode()) > BUTTON_LIMIT or not b["url"].startswith("https://"):
                    raise SystemExit(f"{name}: bad button {b['text']!r}")
        texts[name] = post
    return texts


def send(post, notify=True, timeout=30):
    fields = {
        "chat_id": CHANNEL,
        "text": post["text"],
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
        "disable_notification": not notify,
    }
    if post["buttons"]:
        fields["reply_markup"] = {"inline_keyboard": post["buttons"]}
    return call("sendMessage", fields, timeout=timeout)


class TelegramError(Exception):
    pass


def call(method, fields=None, files=None, timeout=30):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set")
    url = f"{endpoints.TELEGRAM_API}/bot{token}/{method}"
    if files:
        boundary = uuid.uuid4().hex
        body = bytearray()
        for key, value in (fields or {}).items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode()
        for key, (name, data) in files.items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"; filename=\"{name}\"\r\nContent-Type: image/png\r\n\r\n".encode()
            body += data + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        request = urllib.request.Request(url, data=bytes(body), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        request = urllib.request.Request(url, data=json.dumps(fields or {}).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        try:
            payload = json.load(error)
        except ValueError:
            raise TelegramError(f"{method}: HTTP {error.code}") from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise TelegramError(f"{method}: network error {type(error).__name__}") from None
    if not payload.get("ok"):
        raise TelegramError(f"{method}: {payload.get('description', 'unknown error')}")
    return payload["result"]


def tolerant(method, fields=None, files=None):
    try:
        return call(method, fields, files)
    except TelegramError as error:
        if "not modified" in str(error).lower():
            print(f"{method}: already up to date")
            return None
        raise


NEEDS = {
    "check": [],
    "description": ["can_change_info"],
    "photo": ["can_change_info"],
    "welcome": ["can_post_messages", "can_edit_messages"],
    "post": ["can_post_messages"],
    "release": ["can_post_messages"],
    "compare": ["can_post_messages"],
    "announce": ["can_post_messages"],
}


def check_rights(mode):
    me = call("getMe")
    member = call("getChatMember", {"chat_id": CHANNEL, "user_id": me["id"]})
    print(f"bot @{me.get('username')} in {CHANNEL}: {member.get('status')}")
    rights = ["can_post_messages", "can_edit_messages", "can_change_info"]
    for right in rights:
        print(f"  {right}: {bool(member.get(right))}")
    missing = [r for r in NEEDS[mode] if not (member.get("status") == "creator" or member.get(r))]
    if member.get("status") not in ("administrator", "creator") or missing:
        raise SystemExit(f"{mode} needs the bot as an admin with: {', '.join(NEEDS[mode]) or 'admin status'}")


def print_drafts(texts):
    for name, draft in texts.items():
        text = draft
        if isinstance(draft, dict):
            buttons = " | ".join(b["text"] for row in draft["buttons"] for b in row)
            text = f"{draft['text']}\n[{buttons}]"
        print(f"--- {name} ({len(text)})\n{text}")
    print(f"--- today: {datetime.date.today()} -> {scheduled_post(datetime.date.today())['text'].splitlines()[0]}")


def print_store_status():
    ios, android = store_releases()
    today = datetime.datetime.now(datetime.UTC).date()
    for name, r in (("App Store", ios), ("Google Play", android)):
        print(f"{name}: {r['version']} live since {r['released']:%Y-%m-%d %H:%M} UTC, {len(r['notes'])} Persian note lines")
    due = due_store_release(today, ios, android, {r["version"] for r in load_releases()})
    print("due today:", due["version"] if due else "nothing")
    if due:
        print(release_post(due)["text"])


def announce_release():
    today = datetime.datetime.now(datetime.UTC).date()
    ios, android = store_releases()
    print(f"App Store {ios['version']} ({ios['released']:%Y-%m-%d}), Google Play {android['version']} ({android['released']:%Y-%m-%d})")
    due = due_store_release(today, ios, android, {r["version"] for r in load_releases()})
    if not due:
        print("no new version live on both stores in the last day")
        return
    message = send(release_post(due))
    print(f"announced {due['version']} (message {message['message_id']})")


def publish_mode(mode):
    if mode == "description":
        tolerant("setChatTitle", {"chat_id": CHANNEL, "title": TITLE})
        tolerant("setChatDescription", {"chat_id": CHANNEL, "description": description()})
        print("name and description set")
    elif mode == "photo":
        with open(ICON, "rb") as handle:
            tolerant("setChatPhoto", {"chat_id": CHANNEL}, {"photo": ("gheymat.png", handle.read())})
        print("photo set")
    elif mode == "welcome":
        message = send(welcome(), notify=False)
        call("pinChatMessage", {"chat_id": CHANNEL, "message_id": message["message_id"], "disable_notification": True})
        print(f"welcome posted and pinned (message {message['message_id']})")
    elif mode == "post":
        message = send(scheduled_post(datetime.date.today()))
        print(f"posted message {message['message_id']}")
    elif mode == "compare":
        message = send(compare_post())
        print(f"posted compare (message {message['message_id']})")
    elif mode == "announce":
        message = send_announcement()
        print(f"posted announcement (message {message['message_id']})")
    elif mode == "release":
        announce_release()


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "post"
    texts = check_lengths()
    if mode == "dry":
        print_drafts(texts)
        return
    if mode == "detect":
        print_store_status()
        return
    if mode not in NEEDS:
        raise SystemExit(f"unknown mode {mode}")
    check_rights(mode)
    publish_mode(mode)


if __name__ == "__main__":
    main()
