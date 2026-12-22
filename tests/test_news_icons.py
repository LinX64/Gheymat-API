import base64
import json
import pathlib
import struct
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import gheymat_news as news
import headline_log
import news_days
import news_icons as icons

NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def payload_key(monkeypatch):
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", base64.b64encode(bytes(range(32))).decode())


def png(size=64, side=32):
    head = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", side, side)
    return head + b"\0" * max(0, size - len(head))


class Resp:
    def __init__(self, status=200, content=b"", kind="image/png", location=None):
        self.status_code, self.content = status, content
        self.headers = {"content-type": kind, **({"location": location} if location else {})}

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]

    def close(self):
        pass


class Http:
    def __init__(self, pages):
        self.pages, self.gets = pages, []

    def mount(self, prefix, adapter):
        pass

    def get(self, url, headers=None, timeout=None, stream=None, allow_redirects=None):
        assert allow_redirects is False and stream is True
        self.gets.append(url)
        return self.pages.get(url, Resp(404))


def public(host):
    return ["93.184.216.34"]


def fetch(pages, resolve=public):
    http = Http(pages)
    return icons.fetch_icon("a.example", http, resolve, lambda: 0.0), http


def test_accepts_a_small_png():
    assert fetch({"https://a.example/favicon.ico": Resp(content=png())})[0] == png()


@pytest.mark.parametrize("resp", [
    Resp(content=png(9000)),
    Resp(content=png(side=2000)),
    Resp(content=b"\0\0\1\0" + b"x" * 60, kind="image/x-icon"),
    Resp(content=png(), kind="text/html"),
    Resp(content=b"GIF89a" + b"x" * 60),
])
def test_rejects_oversize_and_non_png(resp):
    assert fetch({"https://a.example/favicon.ico": resp})[0] is None


def test_reads_the_icon_link_from_the_home_page():
    page = (b"<html><head><link rel='apple-touch-icon' sizes='180x180' href='/big.png'>"
            b"<link rel=\"shortcut icon\" sizes=\"32x32\" href=\"https://cdn.example/i.png\"></head></html>")
    got, http = fetch({"https://a.example/": Resp(content=page, kind="text/html; charset=utf-8"),
                       "https://cdn.example/i.png": Resp(content=png())})
    assert got == png() and "https://a.example/big.png" not in http.gets


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.2", "::1",
                                     "::ffff:127.0.0.1", "224.0.0.1"])
def test_private_addresses_are_never_requested(address):
    got, http = fetch({}, lambda host: [address])
    assert got is None and http.gets == []


@pytest.mark.parametrize("location", ["https://inner.example/i.png", "http://a.example/i.png",
                                      "https://user@a.example/i.png", "https://a.example:8443/i.png"])
def test_unsafe_redirects_are_not_followed(location):
    resolve = lambda host: ["10.0.0.1"] if host == "inner.example" else public(host)
    got, http = fetch({"https://a.example/favicon.ico": Resp(302, location=location),
                       location: Resp(content=png())}, resolve)
    assert got is None and location not in http.gets


def test_cache_persists_hits_and_misses_between_runs(tmp_path):
    asked = []

    def fake(host):
        asked.append(host)
        return png() if host == "a.example" else None

    urls = ["https://a.example/1", "https://b.example/2"]
    cache = icons.refresh(str(tmp_path), urls, NOW, fake)
    assert cache == {icons.key_of(urls[0]): base64.b64encode(png()).decode()}
    assert icons.refresh(str(tmp_path), urls, NOW + timedelta(hours=1), fake) == cache and len(asked) == 2
    icons.refresh(str(tmp_path), urls, NOW + timedelta(days=2), fake)
    assert asked[2:] == ["b.example"]


def test_the_cache_is_sealed_and_is_not_written_without_a_key(tmp_path, monkeypatch):
    url = "https://a.example/1"
    icons.refresh(str(tmp_path), [url], NOW, lambda host: png())
    stored = b"".join(p.read_bytes() for p in tmp_path.iterdir())
    assert icons.key_of(url).encode() not in stored and base64.b64encode(png()) not in stored
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY")
    monkeypatch.delenv("GHEYMAT_STATE_KEY", raising=False)
    bare = tmp_path / "bare"
    assert icons.refresh(str(bare), [url], NOW, lambda host: png()) and not bare.exists()
    assert icons.load(str(tmp_path)) == {}


def test_attach_sets_the_key_only_when_an_icon_exists_and_fits():
    cache = {icons.key_of("https://a.example/1"): "QUJD"}
    rows = [{"url": "https://a.example/1"}, {"url": "https://b.example/1", "icon": "stale"}]
    out, used = icons.attach(rows, cache, 1000)
    assert out[0]["icon"] in used and "icon" not in out[1] and used == cache
    assert icons.attach(rows, cache, 10) == ([{"url": rows[0]["url"]}, {"url": rows[1]["url"]}], {})


class Store:
    def __init__(self):
        self.docs = {}

    def write(self, logical, obj):
        self.docs[logical] = json.loads(json.dumps(obj))

    def load(self, logical):
        return self.docs.get(logical)


def item(i, url="https://a.example/x", pad=""):
    return {"id": f"{i:016d}", "url": url, "source": "Source A", "publishedAt": "2026-11-09T10:00:00Z",
            "title": "Some headline here" + pad, "lang": "en", "en": "x", "fa": "y", "effect": None, "tagger": None}


def test_news_publish_and_reseal_carry_icons(tmp_path):
    env = {"GHEYMAT_STATE_DIR": str(tmp_path)}
    icons.refresh(str(tmp_path), ["https://a.example/x"], NOW, lambda host: png())
    store = Store()
    old = {**item(2, "https://b.example/x"), "publishedAt": "2026-11-01T10:00:00Z", "icon": "gone"}
    store.docs[news.LOGICAL] = {"generatedAt": "2026-11-09T11:00:00Z",
                                "items": [{**item(1), "icon": "k"}, old], "icons": {"k": "QQ==", "gone": "Qg=="}}
    news.reseal(store.write, store.load(news.LOGICAL), NOW)
    assert store.docs[news.LOGICAL]["icons"] == {"k": "QQ=="}
    days = news_days.update(store.write, store.load, str(tmp_path), store.load(news.LOGICAL), NOW)
    key = icons.key_of("https://a.example/x")
    assert days["icons"] == {key: base64.b64encode(png()).decode()} and days["days"][0]["items"][0]["icon"] == key
    sealed = tmp_path / "archive" / news_days.SEALED_FILE
    stored = headline_log.read_sealed(sealed, headline_log.state_keys(None, news_days.INFO))
    assert "icon" not in json.dumps(stored)
    again = news_days.update(store.write, store.load, str(tmp_path), None, NOW + timedelta(hours=1))
    assert again == days


def test_icons_never_cost_the_archive_a_day(tmp_path, monkeypatch):
    icons.refresh(str(tmp_path), ["https://a.example/x"], NOW, lambda host: png(8000))
    rows = [{**item(i, pad="p" * 200), "publishedAt": f"2026-11-0{i}T10:00:00Z"} for i in range(1, 6)]
    plain = news_days.build(news_days.merge({}, rows), NOW, "2026-11-09T12:00:00Z")
    monkeypatch.setattr(news_days, "MAX_SEALED_BYTES", news_days.sealed_size(plain))
    monkeypatch.setattr(news_days, "ICON_HEADROOM", 0)
    store = Store()
    doc = news_days.update(store.write, store.load, str(tmp_path), {"items": rows}, NOW)
    assert len(doc["days"]) == 5 and "icons" not in doc


def test_a_news_refresh_fetches_icons_after_the_doc_is_written_and_the_brief_reuses_them(tmp_path, monkeypatch):
    from test_gheymat_news import ENV, FEED, FakeHttp, entry, rss
    import gheymat_ai as ai
    import gheymat_snapshot as snap
    env = {**ENV, "GHEYMAT_STATE_DIR": str(tmp_path)}
    store = Store()
    result = news.publish(store.write, store.load, NOW, env=env,
                          http=FakeHttp({FEED: rss([entry("Oil prices rise sharply", "1")])}), clock=lambda: 0.0,
                          log=lambda *_: None)

    def fake_fetch(host):
        assert news.LOGICAL in store.docs
        return png()

    real = icons.refresh
    monkeypatch.setattr(snap.news_icons, "refresh", lambda state, urls, now: real(state, urls, now, fake_fetch))
    monkeypatch.setattr(snap.news_summary, "update", lambda *a: None)
    monkeypatch.setattr(snap, "load_published", lambda out, logical, sealer: store.load(logical))
    monkeypatch.setattr(snap, "write", lambda path, obj: store.write(news.LOGICAL, obj))
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path))
    snap.enrich_news(tmp_path, result, time.monotonic() + 100)
    doc = store.docs[news.LOGICAL]
    key = doc["items"][0]["icon"]
    assert doc["icons"] == {key: base64.b64encode(png()).decode()}
    summary = {"generatedAt": "2026-11-09T12:00:00Z", "points": [{"en": "a", "icon": key}, {"en": "b", "icon": "none"}]}
    (tmp_path / "news_summary.json").write_text(json.dumps({"summary": summary}))
    brief = ai.brief_summary(str(tmp_path), None, NOW)
    assert brief["icons"] == doc["icons"] and brief["summary"]["points"] == [{"en": "a", "icon": key}, {"en": "b"}]


def test_the_cache_keeps_only_the_newest_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(icons, "MAX_CACHED", 2)
    for n in range(4):
        icons.refresh(str(tmp_path), [f"https://s{n}.example/1"], NOW + timedelta(minutes=n), lambda host: png())
    assert set(icons.load(str(tmp_path))) == {icons.key_of(f"https://s{n}.example/1") for n in (2, 3)}


def test_a_host_without_a_full_time_slot_is_left_for_the_next_run(tmp_path):
    now = [0.0]
    asked = []

    def slow(host):
        asked.append(host)
        now[0] += icons.HOST_SECONDS

    urls = [f"https://s{n}.example/1" for n in range(3)]
    icons.refresh(str(tmp_path), urls, NOW, slow, lambda: now[0])
    assert asked == ["s0.example", "s1.example"]
    assert icons.key_of(urls[2]) not in icons.entries(str(tmp_path))
