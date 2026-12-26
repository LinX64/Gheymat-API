import datetime
import io
import json
import urllib.error

import pytest

import telegram_channel as channel


class Body(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def answering(monkeypatch, *replies):
    seen = []
    queue = list(replies)

    def urlopen(request, timeout=None):
        seen.append((request, timeout))
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Body(reply if isinstance(reply, bytes) else json.dumps(reply).encode())

    monkeypatch.setattr(channel.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    return seen


def http_error(code, body):
    return urllib.error.HTTPError("https://example.invalid", code, "x", {}, io.BytesIO(body))


def test_a_call_without_a_token_stops_before_the_network(monkeypatch):
    seen = answering(monkeypatch)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    with pytest.raises(SystemExit, match="TELEGRAM_BOT_TOKEN is not set"):
        channel.call("getMe")
    assert seen == []


def test_a_call_posts_json_and_returns_the_result(monkeypatch):
    seen = answering(monkeypatch, {"ok": True, "result": {"id": 7}})
    assert channel.call("sendMessage", {"text": "x"}, timeout=5) == {"id": 7}
    request, timeout = seen[0]
    assert request.full_url.endswith("/bottest-token/sendMessage") and timeout == 5
    assert json.loads(request.data) == {"text": "x"}
    assert request.get_header("Content-type") == "application/json"


def test_a_call_with_a_file_is_sent_as_a_form(monkeypatch):
    seen = answering(monkeypatch, {"ok": True, "result": True})
    channel.call("setChatPhoto", {"chat_id": "@c"}, {"photo": ("a.png", b"PNGBYTES")})
    request = seen[0][0]
    boundary = request.get_header("Content-type").split("boundary=")[1]
    assert request.data.startswith(f"--{boundary}\r\n".encode())
    assert b'name="chat_id"\r\n\r\n@c\r\n' in request.data
    assert b'filename="a.png"\r\nContent-Type: image/png\r\n\r\nPNGBYTES\r\n' in request.data
    assert request.data.endswith(f"--{boundary}--\r\n".encode())


@pytest.mark.parametrize("reply,message", [
    ({"ok": False, "description": "chat not found"}, "getMe: chat not found"),
    ({"ok": False}, "getMe: unknown error"),
    (http_error(403, b'{"ok": false, "description": "forbidden"}'), "getMe: forbidden"),
    (http_error(502, b"<html>"), "getMe: HTTP 502"),
    (urllib.error.URLError("down"), "getMe: network error URLError"),
    (TimeoutError(), "getMe: network error TimeoutError"),
])
def test_call_failures_name_the_method_and_never_the_token(monkeypatch, reply, message):
    answering(monkeypatch, reply)
    with pytest.raises(channel.TelegramError) as caught:
        channel.call("getMe")
    assert str(caught.value) == message


def test_only_not_modified_is_tolerated(monkeypatch, capsys):
    answering(monkeypatch, {"ok": False, "description": "Bad Request: message is NOT MODIFIED"},
              {"ok": False, "description": "no rights"})
    assert channel.tolerant("setChatTitle") is None
    assert capsys.readouterr().out == "setChatTitle: already up to date\n"
    with pytest.raises(channel.TelegramError):
        channel.tolerant("setChatTitle")


def test_store_page_fetch_reports_the_host_only(monkeypatch):
    seen = answering(monkeypatch, "سلام".encode(), urllib.error.URLError("down"))
    assert channel.fetch("https://store.invalid/app?id=1") == "سلام"
    assert seen[0][1] == 30
    with pytest.raises(channel.StoreError) as caught:
        channel.fetch("https://store.invalid/app?id=1")
    assert str(caught.value) == "store.invalid: URLError"


def test_an_empty_app_store_answer_is_an_error():
    with pytest.raises(channel.StoreError, match="returned no app"):
        channel.parse_ios('{"results": []}')


GOOD = {"version": "1.9.0", "platforms": ["ios"], "announce_on": "2026-12-05", "notes": ["x"]}


@pytest.mark.parametrize("change,message", [
    ({"version": "1.x"}, "is not like 1.9.0"),
    ({"version": ""}, "is not like 1.9.0"),
    ({"platforms": []}, "platforms must be"),
    ({"platforms": ["ios", "web"]}, "platforms must be"),
    ({"notes": []}, "notes must be"),
    ({"notes": ["  "]}, "notes must be"),
])
def test_a_broken_release_entry_stops_the_run(tmp_path, change, message):
    path = tmp_path / "releases.json"
    path.write_text(json.dumps([dict(GOOD, **change)]), encoding="utf-8")
    with pytest.raises(SystemExit, match=message):
        channel.load_releases(path)


class Bot:
    def __init__(self, status="administrator", **rights):
        self.member = {"status": status, **rights}
        self.calls = []

    def __call__(self, method, fields=None, files=None, timeout=30):
        self.calls.append((method, fields, files))
        if method == "getMe":
            return {"id": 1, "username": "bot"}
        if method == "getChatMember":
            return self.member
        return {"message_id": 5}


def run(monkeypatch, mode, bot):
    monkeypatch.setattr(channel, "call", bot)
    monkeypatch.setattr(channel.sys, "argv", ["telegram_channel.py"] + ([mode] if mode else []))
    channel.main()
    return [c for c in bot.calls if c[0] not in ("getMe", "getChatMember")]


ALL = {"can_post_messages": True, "can_edit_messages": True, "can_change_info": True}


@pytest.mark.parametrize("bot", [Bot("member", **ALL), Bot("administrator", can_post_messages=False)])
def test_posting_needs_an_admin_with_the_right(monkeypatch, bot):
    with pytest.raises(SystemExit, match="needs the bot as an admin with: can_post_messages"):
        run(monkeypatch, "post", bot)
    assert [c[0] for c in bot.calls] == ["getMe", "getChatMember"]


def test_the_creator_needs_no_listed_rights(monkeypatch, capsys):
    sent = run(monkeypatch, "compare", Bot("creator"))
    assert [c[0] for c in sent] == ["sendMessage"]
    assert sent[0][1]["text"] == channel.COMPARE_POST
    assert "posted compare (message 5)" in capsys.readouterr().out


def test_checking_rights_alone_sends_nothing(monkeypatch):
    assert run(monkeypatch, "check", Bot()) == []


def test_default_mode_posts_the_scheduled_message(monkeypatch, capsys):
    sent = run(monkeypatch, None, Bot(**ALL))
    assert sent[0][1]["text"] == channel.scheduled_post(datetime.date.today())["text"]
    assert capsys.readouterr().out.endswith("posted message 5\n")


def test_description_and_photo_modes_set_the_channel(monkeypatch):
    sent = run(monkeypatch, "description", Bot(**ALL))
    assert [c[0] for c in sent] == ["setChatTitle", "setChatDescription"]
    assert sent[0][1]["title"] == channel.TITLE
    assert sent[1][1]["description"] == channel.description()
    sent = run(monkeypatch, "photo", Bot(**ALL))
    assert [c[0] for c in sent] == ["setChatPhoto"]
    assert sent[0][2]["photo"][1][:4] == b"\x89PNG"


def test_welcome_is_sent_silently_and_pinned(monkeypatch):
    sent = run(monkeypatch, "welcome", Bot(**ALL))
    assert [c[0] for c in sent] == ["sendMessage", "pinChatMessage"]
    assert sent[0][1]["disable_notification"] is True
    assert sent[1][1]["message_id"] == 5


def test_dry_run_prints_every_post_without_the_network(monkeypatch, capsys):
    bot = Bot()
    run(monkeypatch, "dry", bot)
    out = capsys.readouterr().out
    assert bot.calls == []
    for name in ("--- welcome", "--- rating", "--- tip0", "--- description", "--- today:"):
        assert name in out


def test_an_unknown_mode_is_refused_before_the_network(monkeypatch):
    bot = Bot()
    with pytest.raises(SystemExit, match="unknown mode wipe"):
        run(monkeypatch, "wipe", bot)
    assert bot.calls == []


def stores(monkeypatch, version):
    released = datetime.datetime.combine(
        datetime.datetime.now(datetime.UTC).date(), datetime.time(8), datetime.UTC
    )
    found = {"version": version, "released": released, "notes": ["نکته"]}
    monkeypatch.setattr(channel, "store_releases", lambda: (found, dict(found)))


def test_a_version_live_on_both_stores_is_announced(monkeypatch, capsys):
    stores(monkeypatch, "99.0.0")
    sent = run(monkeypatch, "release", Bot(**ALL))
    assert [c[0] for c in sent] == ["sendMessage"]
    assert "۹۹.۰.۰" in sent[0][1]["text"]
    assert "announced 99.0.0 (message 5)" in capsys.readouterr().out


def already_announced(monkeypatch):
    listed = dict(GOOD, announce_on=datetime.date(2026, 12, 5))
    monkeypatch.setattr(channel, "load_releases", lambda: [listed])


def test_nothing_new_announces_nothing(monkeypatch, capsys):
    already_announced(monkeypatch)
    stores(monkeypatch, GOOD["version"])
    assert run(monkeypatch, "release", Bot(**ALL)) == []
    assert "no new version" in capsys.readouterr().out


@pytest.mark.parametrize("version,line", [("99.0.0", "due today: 99.0.0"), (None, "due today: nothing")])
def test_detect_reports_without_posting(monkeypatch, capsys, version, line):
    already_announced(monkeypatch)
    stores(monkeypatch, version or GOOD["version"])
    bot = Bot()
    run(monkeypatch, "detect", bot)
    out = capsys.readouterr().out
    assert bot.calls == [] and line in out
    assert "App Store:" in out and "Google Play:" in out
