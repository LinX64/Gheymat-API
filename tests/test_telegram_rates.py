import json
import pathlib
import re
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import telegram_rates as tr

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENV = {"TELEGRAM_BOT_TOKEN": "123:secret-token"}
NOW = datetime(2026, 12, 9, 10, 5, tzinfo=timezone.utc)
RATES = [
    {"code": "usd", "sell": 85200, "buy": 85000, "price": None},
    {"code": "eur", "sell": 99000, "buy": 98800, "price": None},
    {"code": "gram", "sell": 6800000, "buy": 6790000, "price": None},
    {"code": "emami", "sell": 72500000, "buy": 72000000, "price": None},
]


class Send:
    def __init__(self, ok=True):
        self.ok = ok
        self.texts = []
        self.posts = []

    def __call__(self, post):
        self.posts.append(post)
        self.texts.append(post["text"])
        if not self.ok:
            raise tr.telegram_channel.TelegramError("sendMessage: Too Many Requests")
        return True


def go(tmp, send, rates=RATES, now=NOW, env=ENV, logs=None):
    log = (logs if logs is not None else []).append
    return tr.run(env, None if tmp is None else str(tmp), rates, now, log, send)


def test_post_shows_only_rates_and_time(tmp_path):
    send = Send()
    assert go(tmp_path, send)
    text = send.texts[0]
    assert "۸۵٬۲۰۰" in text and "۶٬۸۰۰٬۰۰۰" in text and "۷۲٬۵۰۰٬۰۰۰" in text
    assert "۹۹٬۰۰۰" not in text
    assert "۱۳:۳۵" in text
    assert text.split("\n\n")[1] == "#قیمت\n📢 " + tr.telegram_channel.CHANNEL
    assert "https://" not in text
    assert text.endswith("#قیمت\n📢 " + tr.telegram_channel.CHANNEL)
    assert send.posts[0]["buttons"] == []
    assert len(text) <= tr.telegram_channel.MESSAGE_LIMIT


def test_prices_are_bold(tmp_path):
    send = Send()
    assert go(tmp_path, send)
    lines = send.texts[0].split("\n")
    assert lines[0] == "💵 دلار: <b>۸۵٬۲۰۰ تومن</b>"
    assert lines[1] == "🔸 طلای ۱۸ عیار (گرم): <b>۶٬۸۰۰٬۰۰۰ تومن</b>"
    assert lines[2] == "🌖 سکه امامی: <b>۷۲٬۵۰۰٬۰۰۰ تومن</b>"
    assert send.texts[0].count("<b>") == 3


def test_default_send_posts_html_quietly_with_short_timeout(monkeypatch):
    calls = []
    monkeypatch.setattr(tr.telegram_channel, "call", lambda method, fields=None, files=None, timeout=30: calls.append((method, fields, timeout)))
    tr._default_send({"text": "<b>x</b>", "buttons": [[{"text": "a", "url": "https://x"}]]})
    method, fields, timeout = calls[0]
    assert method == "sendMessage" and timeout == 10
    assert fields["parse_mode"] == "HTML" and fields["disable_notification"] is True
    assert fields["link_preview_options"] == {"is_disabled": True}
    assert fields["reply_markup"] == {"inline_keyboard": [[{"text": "a", "url": "https://x"}]]}


def test_rates_appear_in_fixed_order(tmp_path):
    send = Send()
    go(tmp_path, send, rates=list(reversed(RATES)))
    text = send.texts[0]
    assert text.index("۸۵٬۲۰۰") < text.index("۶٬۸۰۰٬۰۰۰") < text.index("۷۲٬۵۰۰٬۰۰۰")


def test_waits_two_hours_between_posts(tmp_path):
    send = Send()
    assert go(tmp_path, send)
    moved = [dict(r, sell=r["sell"] + 100) for r in RATES]
    assert not go(tmp_path, send, rates=moved, now=NOW.replace(hour=12, minute=4))
    assert go(tmp_path, send, rates=moved, now=NOW.replace(hour=12, minute=5))
    assert len(send.texts) == 2


def test_unchanged_rates_are_not_reposted(tmp_path):
    send = Send()
    assert go(tmp_path, send)
    assert not go(tmp_path, send, now=NOW.replace(hour=17, minute=20))
    assert len(send.texts) == 1


def test_missing_rate_skips_post(tmp_path):
    send = Send()
    assert not go(tmp_path, send, rates=[r for r in RATES if r["code"] != "emami"])
    assert not go(tmp_path, send, rates=[dict(r, sell=None) if r["code"] == "usd" else r for r in RATES])
    assert send.texts == []


def test_no_token_does_nothing(tmp_path):
    send = Send()
    assert not go(tmp_path, send, env={})
    assert send.texts == []


def test_failure_is_logged_without_token_and_retried_next_time(tmp_path):
    logs = []
    assert not go(tmp_path, Send(ok=False), logs=logs)
    assert logs and all("secret-token" not in line for line in logs)
    assert not go(tmp_path, Send(), now=NOW.replace(minute=6))
    send = Send()
    assert go(tmp_path, send, now=NOW.replace(hour=17, minute=10))


def test_state_holds_only_time_and_values(tmp_path):
    go(tmp_path, Send())
    state = json.loads((tmp_path / tr.STATE_FILE).read_text())
    assert set(state) == {"at", "values"}


def test_runs_without_state_dir():
    assert go(None, Send())


def test_snapshot_calls_it_and_workflow_passes_token():
    snapshot = (ROOT / "tools/gheymat_snapshot.py").read_text()
    assert "telegram_rates.run(" in snapshot
    workflow = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    assert "TELEGRAM_BOT_TOKEN: ${{ github.ref == 'refs/heads/master' && secrets.TELEGRAM_BOT_TOKEN || '' }}" in workflow
    import publish_loop
    assert "TELEGRAM_BOT_TOKEN" in publish_loop.APP_SECRETS[1:]


def test_persian_digits_only_outside_links(tmp_path):
    send = Send()
    go(tmp_path, send)
    text = send.texts[0].replace(tr.telegram_channel.CHANNEL, "")
    assert not re.search(r"[0-9]", text)


def test_send_killed_after_delivery_does_not_repost(tmp_path):
    def killed(post):
        raise SystemExit(1)

    try:
        go(tmp_path, killed)
    except SystemExit:
        pass
    send = Send()
    assert not go(tmp_path, send, now=NOW.replace(hour=17, minute=30))
    assert send.texts == []


def test_time_shows_when_prices_were_observed(tmp_path):
    send = Send()
    tr.run(ENV, str(tmp_path), RATES, NOW, lambda *_: None, send, observed_at="2026-12-09T09:58:00Z")
    assert "۱۳:۲۸" in send.texts[0]



def test_unwritable_state_skips_post(tmp_path, monkeypatch):
    send = Send()

    def boom(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(tr, "_write_atomic", boom)
    logs = []
    assert not go(tmp_path, send, logs=logs)
    assert send.texts == []
    assert logs == ["telegram-rates: skipped (OSError)"]


@pytest.mark.parametrize("content", ["[]", "null", "{bad", '{"at": "x", "values": {}}'])
def test_corrupt_state_does_not_silence_channel(tmp_path, content):
    (tmp_path / tr.STATE_FILE).write_text(content)
    send = Send()
    assert go(tmp_path, send)
    assert len(send.texts) == 1


def test_wrangler_deploy_env_drops_telegram_token():
    src = (ROOT / "tools/publish_loop.py").read_text()
    block = src[src.index("scrub_deploy = ("):src.index("code, output = self.env.run(", src.index("scrub_deploy = ("))]
    assert '"TELEGRAM_BOT_TOKEN"' in block and '"LIVE_NOTIFY_SECRET"' in block


def _with(code, sell, rates=RATES):
    return [dict(r, sell=sell) if r["code"] == code else r for r in rates]


def test_gold_gram_jitter_alone_is_not_posted(tmp_path):
    send = Send()
    assert go(tmp_path, send)
    assert not go(tmp_path, send, rates=_with("gram", 6800000 + 12000), now=NOW.replace(hour=17, minute=20))
    assert not go(tmp_path, send, rates=_with("gram", 6800000 - 30000), now=NOW.replace(hour=17, minute=30))
    assert len(send.texts) == 1


def test_gold_gram_drift_is_measured_from_the_last_post(tmp_path):
    send = Send()
    assert go(tmp_path, send)
    assert not go(tmp_path, send, rates=_with("gram", 6820000), now=NOW.replace(hour=17, minute=20))
    assert go(tmp_path, send, rates=_with("gram", 6840000), now=NOW.replace(hour=17, minute=30))
    assert len(send.texts) == 2


def test_dollar_or_coin_change_posts_with_current_gold(tmp_path):
    send = Send()
    assert go(tmp_path, send)
    moved = _with("usd", 85300, _with("gram", 6801234))
    assert go(tmp_path, send, rates=moved, now=NOW.replace(hour=17, minute=20))
    assert "۶٬۸۰۱٬۲۳۴" in send.texts[-1]
    assert go(tmp_path, send, rates=_with("emami", 72600000, moved), now=NOW.replace(day=10, minute=30))
    assert len(send.texts) == 3


def test_gold_from_price_field_and_downward_moves(tmp_path):
    rates = [dict(r, sell=None, price=6800000) if r["code"] == "gram" else r for r in RATES]
    send = Send()
    assert go(tmp_path, send, rates=rates)
    small = [dict(r, price=6780000) if r["code"] == "gram" else r for r in rates]
    assert not go(tmp_path, send, rates=small, now=NOW.replace(hour=17, minute=20))
    big = [dict(r, price=6760000) if r["code"] == "gram" else r for r in rates]
    assert go(tmp_path, send, rates=big, now=NOW.replace(hour=17, minute=30))
    assert len(send.texts) == 2


def test_notify_mode_sends_from_the_published_documents(tmp_path, monkeypatch):
    import gheymat_snapshot as snap
    import live_notify

    calls = []
    docs = {"v1/latest": {"rates": RATES, "fetchedAt": "2026-12-09T09:58:00Z"}}
    monkeypatch.setattr(snap, "load_published", lambda out, logical, sealer: docs.get(logical))
    monkeypatch.setattr(snap.Sealer, "from_env", classmethod(lambda cls: None))
    monkeypatch.setattr(live_notify, "run", lambda env, state, rates, daily, today, as_of, **kwargs:
                        calls.append(("live", rates, as_of)))
    monkeypatch.setattr(tr, "run", lambda env, state, rates, now, **kwargs:
                        calls.append(("channel", rates, kwargs["observed_at"])))
    monkeypatch.setattr(sys, "argv", ["x", "--out", str(tmp_path), "--notify"])
    assert snap.main() == 0
    assert calls == [("live", RATES, "2026-12-09T09:58:00Z"), ("channel", RATES, "2026-12-09T09:58:00Z")]
