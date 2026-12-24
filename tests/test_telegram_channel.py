import datetime
import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("telegram_channel", ROOT / "tools/telegram_channel.py")
channel = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(channel)


def without_urls(text):
    return re.sub(r"https://\S+", "", text)


def test_every_text_fits_telegram_limits(monkeypatch):
    for live in ("", "1"):
        monkeypatch.setenv("TELEGRAM_ANDROID_LIVE", live)
        channel.check_lengths()


def text_of(post):
    return post if isinstance(post, str) else post["text"]


def test_no_rate_numbers_in_any_text(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ANDROID_LIVE", "1")
    versions = {r["version"].translate(channel.PERSIAN_DIGITS) for r in channel.load_releases()}
    for name, post in channel.check_lengths().items():
        text = without_urls(text_of(post))
        for version in versions:
            text = text.replace(version, "")
        digits = re.findall(r"[0-9۰-۹]+", text)
        assert all(d == "۱۳۹۷" for d in digits), (name, digits)


def test_posts_have_no_raw_links_and_valid_html(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ANDROID_LIVE", "1")
    for name, post in channel.all_posts().items():
        assert "https://" not in post["text"], name
        assert post["buttons"], name
        stripped = re.sub(r"</?b>", "", post["text"])
        assert "<" not in stripped and ">" not in stripped, name
        assert post["text"].count("<b>") == post["text"].count("</b>"), name


def release(version, announce_on, platforms=("ios", "android")):
    return {"version": version, "platforms": list(platforms), "announce_on": announce_on, "notes": ["x"]}


def test_release_goes_out_on_first_slot_once():
    releases = [release("1.9.0", datetime.date(2026, 12, 6))]
    posted = []
    day = datetime.date(2026, 12, 1)
    while day < datetime.date(2027, 1, 1):
        if day.weekday() in channel.SLOT_BY_WEEKDAY:
            if channel.RELEASE_TAG in channel.scheduled_post(day, releases)["text"]:
                posted.append(day)
        day += datetime.timedelta(days=1)
    assert posted == [datetime.date(2026, 12, 7)]


def test_release_on_slot_day_and_newest_wins():
    releases = [release("1.9.0", datetime.date(2026, 12, 9)), release("1.10.0", datetime.date(2026, 12, 8))]
    post = channel.scheduled_post(datetime.date(2026, 12, 9), releases)
    assert "۱.۱۰.۰" in post["text"]


def test_release_buttons_follow_platforms(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ANDROID_LIVE", "")
    both = channel.release_post(release("1.9.0", datetime.date(2026, 12, 7)))
    urls = [b["url"] for row in both["buttons"] for b in row]
    assert any("apps.apple.com" in u for u in urls) and any("play.google.com" in u for u in urls)
    ios = channel.release_post(release("1.9.1", datetime.date(2026, 12, 7), ("ios",)))
    assert all("play.google.com" not in b["url"] for row in ios["buttons"] for b in row)
    assert "اندروید" not in ios["text"]


def test_release_file_is_valid():
    for r in channel.load_releases():
        assert not re.search(r"[0-9۰-۹]", " ".join(r["notes"])), r["version"]


def test_bad_release_file_fails(tmp_path):
    path = tmp_path / "r.json"
    path.write_text('[{"version": "1.9", "platforms": ["web"], "announce_on": "2026-12-07", "notes": ["x"]}]')
    try:
        channel.load_releases(str(path))
    except SystemExit:
        return
    raise AssertionError("bad platform accepted")


def test_rotation_shows_every_post_once_per_cycle():
    pool = len(channel.POSTS) + 1
    day = datetime.date(2026, 11, 23)
    seen = []
    while len(seen) < pool:
        if day.weekday() in (0, 2, 5):
            seen.append(channel.post_index(day))
        day += datetime.timedelta(days=1)
    assert sorted(seen) == list(range(pool))


def test_android_link_only_when_live(monkeypatch):
    def urls(post):
        return " ".join(b["url"] for row in post["buttons"] for b in row)

    monkeypatch.setenv("TELEGRAM_ANDROID_LIVE", "")
    assert "play.google.com" not in urls(channel.welcome())
    assert "play.google.com" not in urls(channel.tip_post(channel.POSTS[0]))
    monkeypatch.setenv("TELEGRAM_ANDROID_LIVE", "1")
    assert "play.google.com" in urls(channel.welcome())
    assert "play.google.com" in urls(channel.rating_post())
    assert "play.google.com" in channel.description()


def telegram_job():
    text = (ROOT / ".github/workflows/report.yml").read_text()
    return text.split("\n  telegram:\n")[1].split("\n  test:\n")[0]


def test_workflow_pins_actions_and_keeps_token_in_env():
    text = telegram_job()
    for use in re.findall(r"uses:\s*(\S+)", text):
        assert re.search(r"@[0-9a-f]{40}$", use), use
    assert "secrets.TELEGRAM_BOT_TOKEN" in text
    assert "${{ inputs" not in text.split("run:")[1].splitlines()[0]


def test_channel_photo_is_a_png():
    data = Path(channel.ICON).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(data) < 10 * 1024 * 1024


IOS_NOTES = (
    "• ظاهر تازه صفحه‌های پرو و صفحه اشتراک\n• وضعیت بالای صفحه حالا می‌گوید: «زنده · ۲ دقیقه پیش»\n\n"
    "• Pro screens have a fresh look\n• Header status now reads \"Live · 2 min ago\""
)


def utc(*args):
    return datetime.datetime(*args, tzinfo=datetime.timezone.utc)


def store(version, released, notes=("نکته",)):
    return {"version": version, "released": released, "notes": list(notes)}


def test_persian_notes_stop_at_english_section():
    assert channel.persian_lines(IOS_NOTES) == [
        "ظاهر تازه صفحه‌های پرو و صفحه اشتراک",
        "وضعیت بالای صفحه حالا می‌گوید: «زنده · ۲ دقیقه پیش»",
    ]
    assert channel.persian_lines("نسخهٔ ۱.۹.۰:<br>• خلاصهٔ امروز<br>• پیش‌بینی &amp; هشدار") == [
        "خلاصهٔ امروز", "پیش‌بینی & هشدار",
    ]


def test_parse_ios_lookup():
    payload = json.dumps({"resultCount": 1, "results": [{
        "version": "1.9.0", "currentVersionReleaseDate": "2026-12-05T18:10:44Z", "releaseNotes": IOS_NOTES,
    }]})
    r = channel.parse_ios(payload)
    assert r["version"] == "1.9.0"
    assert r["released"] == utc(2026, 12, 5, 18, 10, 44)
    assert len(r["notes"]) == 2


def play_page(app):
    data = [None, [None, None, app]]
    return (
        "<script>AF_initDataCallback({key: 'ds:4', hash: '1', data:[1], sideChannel: {}});</script>"
        f"<script>AF_initDataCallback({{key: 'ds:5', hash: '2', data:{json.dumps(data, ensure_ascii=False)}, sideChannel: {{}}}});</script>"
    )


def test_parse_play_page():
    app = [None] * 112 + [{
        "141": [[["1.9.0"]], [[[37]], [[[26, "8.0"]]]]],
        "145": [None, [None, "نسخهٔ ۱.۹.۰:<br>• خلاصهٔ امروز<br>• پیش‌بینی هفته"]],
        "146": [["۱۴ آذر ۱۴۰۵", [1796475783, 625000000]]],
    }]
    r = channel.parse_play(play_page(app))
    assert r["version"] == "1.9.0"
    assert r["released"] == datetime.datetime.fromtimestamp(1796475783, datetime.timezone.utc)
    assert r["notes"] == ["خلاصهٔ امروز", "پیش‌بینی هفته"]


def test_parse_play_dense_layout():
    app = [None] * 146
    app[140] = [[["1.9.0"]]]
    app[144] = [None, [None, "خلاصهٔ امروز"]]
    app[145] = [[None, [1764950000]]]
    r = channel.parse_play(play_page(app))
    assert r["version"] == "1.9.0"
    assert r["notes"] == ["خلاصهٔ امروز"]


def test_store_version_must_look_like_a_version():
    app = [None] * 112 + [{"141": [[["Varies with device"]]], "146": [[None, [1796475783]]]}]
    try:
        channel.parse_play(play_page(app))
    except channel.StoreError:
        return
    raise AssertionError("non-version accepted")


def test_long_store_notes_are_trimmed_to_fit():
    ios = store("2.0.0", utc(2026, 12, 10, 8, 0))
    ios["notes"] = ["خلاصه " * 120] * 12
    android = store("2.0.0", utc(2026, 12, 9, 14, 0))
    due = channel.due_store_release(datetime.date(2026, 12, 10), ios, android, set())
    assert 0 < len(due["notes"]) < 12
    assert len(channel.release_post(due)["text"]) <= channel.MESSAGE_LIMIT


def test_parse_play_layout_change_fails_loudly():
    try:
        channel.parse_play("<html>nothing here</html>")
    except channel.StoreError:
        return
    raise AssertionError("missing version accepted")


def test_announced_once_when_both_stores_have_it():
    ios = store("2.0.0", utc(2026, 12, 10, 8, 0))
    android = store("2.0.0", utc(2026, 12, 11, 14, 0))
    posted = [
        day for day in (datetime.date(2026, 12, d) for d in range(9, 16))
        if channel.due_store_release(day, ios, android, set())
    ]
    assert posted == [datetime.date(2026, 12, 12)]


def test_not_announced_while_one_store_lags():
    ios = store("2.0.0", utc(2026, 12, 10, 8, 0))
    android = store("1.9.0", utc(2026, 12, 5, 8, 0))
    for d in range(9, 16):
        assert channel.due_store_release(datetime.date(2026, 12, d), ios, android, set()) is None


def test_versions_in_release_file_are_not_announced_twice():
    ios = store("1.9.0", utc(2026, 12, 5, 18, 0))
    android = store("1.9.0", utc(2026, 12, 5, 12, 0))
    assert channel.due_store_release(datetime.date(2026, 12, 6), ios, android, set())
    assert channel.due_store_release(datetime.date(2026, 12, 6), ios, android, {"1.9.0"}) is None


def test_store_release_post_has_both_buttons_and_ios_notes():
    ios = store("2.0.0", utc(2026, 12, 10, 8, 0), ["از آیفون"])
    android = store("2.0.0", utc(2026, 12, 10, 9, 0), ["از اندروید"])
    post = channel.release_post(channel.due_store_release(datetime.date(2026, 12, 11), ios, android, set()))
    assert "از آیفون" in post["text"] and "از اندروید" not in post["text"]
    urls = " ".join(b["url"] for row in post["buttons"] for b in row)
    assert "apps.apple.com" in urls and "play.google.com" in urls


def test_workflow_runs_release_check_daily():
    text = telegram_job()
    assert 'cron: "0 9 * * *"' in (ROOT / ".github/workflows/report.yml").read_text()
    assert "github.event.schedule == '0 9 * * *' && 'release'" in text
    assert channel.RELEASE_CHECK_HOUR == 9


def test_description_has_every_link_within_limit(monkeypatch):
    for live in ("", "1"):
        monkeypatch.setenv("TELEGRAM_ANDROID_LIVE", live)
        text = channel.description()
        assert len(text) <= channel.DESCRIPTION_LIMIT
        assert channel.IOS_SHORT in text and channel.WEBSITE in text
        assert (channel.PLAY_SHORT in text) == bool(live)


def test_send_without_buttons_has_no_keyboard(monkeypatch):
    calls = []
    monkeypatch.setattr(channel, "call", lambda method, fields=None, files=None, timeout=30: calls.append(fields))
    channel.send({"text": "x", "buttons": []})
    assert "reply_markup" not in calls[0]


def test_store_releases_bypasses_cached_app_store_lookup(monkeypatch):
    urls = []
    monkeypatch.setattr(channel, "fetch", lambda url: urls.append(url) or url)
    monkeypatch.setattr(channel, "parse_ios", lambda payload: payload)
    monkeypatch.setattr(channel, "parse_play", lambda page: page)
    monkeypatch.setattr(channel.time, "time", lambda: 1796908952.5)
    ios, play = channel.store_releases()
    assert ios == channel.IOS_LOOKUP + "&country=us&t=1796908952"
    assert play == channel.PLAY_PAGE


def test_compare_post_links_both_languages_and_fits():
    post = channel.compare_post()
    assert post["buttons"] == []
    assert "https://gheymatapp.com/fa/compare" in post["text"]
    assert "https://gheymatapp.com/compare" in post["text"]
    assert post["text"].index("/fa/compare") < post["text"].index("Gheymat AI vs")
    assert len(post["text"]) <= channel.MESSAGE_LIMIT
    assert not set("<>&") & set(post["text"])
    assert channel.NEEDS["compare"] == ["can_post_messages"]


def test_announcement_sends_the_picture_with_its_caption(monkeypatch):
    calls = []
    monkeypatch.setattr(channel, "call", lambda *args: calls.append(args) or {"message_id": 1})
    assert channel.send_announcement() == {"message_id": 1}
    method, fields, files = calls[0]
    assert method == "sendPhoto"
    assert fields["chat_id"] == channel.CHANNEL
    assert "https://gheymatapp.com/fa" in fields["caption"]
    assert files["photo"][1].startswith(b"\x89PNG")
    assert channel.NEEDS["announce"] == ["can_post_messages"]


def test_announcement_with_a_long_caption_is_refused(tmp_path):
    (tmp_path / "a.txt").write_text("x" * (channel.CAPTION_LIMIT + 1))
    try:
        channel.announcement(str(tmp_path / "a"))
    except SystemExit as error:
        assert "limit 1024" in str(error)
    else:
        raise AssertionError("long caption was accepted")


def test_workflow_offers_the_announcement_and_checks_out_its_files():
    text = telegram_job()
    assert "announce]" in (ROOT / ".github/workflows/report.yml").read_text()
    assert "tools/telegram_announcement.png" in text
    assert "tools/telegram_announcement.txt" in text
