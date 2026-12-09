import datetime
import importlib.util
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
    releases = channel.load_releases()
    assert releases
    for r in releases:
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


def test_workflow_pins_actions_and_keeps_token_in_env():
    text = (ROOT / ".github/workflows/telegram-channel.yml").read_text()
    for use in re.findall(r"uses:\s*(\S+)", text):
        assert re.search(r"@[0-9a-f]{40}$", use), use
    assert "secrets.TELEGRAM_BOT_TOKEN" in text
    assert "${{ inputs" not in text.split("run:")[1].splitlines()[0]


def test_channel_photo_is_a_png():
    data = Path(channel.ICON).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(data) < 10 * 1024 * 1024
