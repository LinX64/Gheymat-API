import base64
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import archive_store
import live_close as lc
import live_notify as ln
import metal_closes as mc
import night_export
import rebuild_long_history as rebuild

KEY = lc.derive_key({lc.ENV_KEY: base64.b64encode(bytes(range(32))).decode()})
quiet = lambda *_: None


def refuse(*args, **kwargs):
    raise OSError("disk full")


def test_a_failed_archive_write_keeps_the_old_file_and_no_leftovers(tmp_path, monkeypatch):
    archive_store.append(tmp_path, "news", {"date": "2026-11-01"})
    before = (tmp_path / "archive" / "news.json").read_bytes()
    monkeypatch.setattr(archive_store.os, "replace", refuse)
    with pytest.raises(OSError):
        archive_store.append(tmp_path, "news", {"date": "2026-11-02"})
    assert (tmp_path / "archive" / "news.json").read_bytes() == before
    assert [p.name for p in (tmp_path / "archive").iterdir()] == ["news.json"]


def test_an_archive_that_is_not_a_list_is_backed_up_and_restarted(tmp_path):
    path = tmp_path / "archive" / "news.json"
    path.parent.mkdir()
    path.write_text('{"date": "x"}', encoding="utf-8")
    logs = []
    assert archive_store.load(tmp_path, "news", logs.append) == []
    assert logs == ["archive news: not a list, treated as empty"]
    assert archive_store.append(tmp_path, "news", {"date": "2026-11-02"}, quiet)
    assert (tmp_path / "archive" / "news.json.corrupt").read_text(encoding="utf-8") == '{"date": "x"}'


def test_an_archive_is_still_restarted_when_the_backup_cannot_be_written(tmp_path):
    path = tmp_path / "archive" / "news.json"
    (tmp_path / "archive" / "news.json.corrupt").mkdir(parents=True)
    path.write_text("{bad", encoding="utf-8")
    assert archive_store.append(tmp_path, "news", {"date": "2026-11-02"}, quiet)
    assert archive_store.load(tmp_path, "news") == [{"date": "2026-11-02"}]


@pytest.mark.parametrize("data", [["not", "a", "dict"], {"2026-11-01": 5}, {"2026-11-01": {"a": -1}},
                                  {"2026-11-01": {"a": "1"}}])
def test_a_close_log_with_the_wrong_shape_reads_as_empty(tmp_path, data):
    (tmp_path / lc.FILE_NAME).write_bytes(lc._encrypt(KEY, data))
    assert lc.read(tmp_path, KEY) == {}


def test_reading_without_a_key_or_a_file_gives_nothing(tmp_path):
    assert lc.read(tmp_path, None) == {}
    assert lc.read(tmp_path, KEY) == {}


def test_an_unreadable_close_log_is_left_alone(tmp_path):
    (tmp_path / lc.FILE_NAME).mkdir()
    assert lc.record(tmp_path, "2026-11-09", {"a": 1.0}, KEY, quiet) is False
    assert (tmp_path / lc.FILE_NAME).is_dir()


def test_close_log_is_skipped_when_it_cannot_be_backed_up(tmp_path, monkeypatch):
    (tmp_path / lc.FILE_NAME).write_bytes(b"garbage")
    logs = []
    monkeypatch.setattr("builtins.open", refuse)
    assert lc.record(tmp_path, "2026-11-09", {"a": 1.0}, KEY, logs.append) is False
    assert logs == ["live-close: unreadable, skipped"]
    assert (tmp_path / lc.FILE_NAME).read_bytes() == b"garbage"


def test_a_failed_close_write_keeps_the_old_log_and_no_leftovers(tmp_path, monkeypatch):
    lc.record(tmp_path, "2026-11-09", {"a": 1.0}, KEY)
    before = (tmp_path / lc.FILE_NAME).read_bytes()
    monkeypatch.setattr(lc.os, "replace", refuse)
    with pytest.raises(OSError):
        lc.record(tmp_path, "2026-11-10", {"a": 2.0}, KEY)
    assert (tmp_path / lc.FILE_NAME).read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [lc.FILE_NAME]


def test_a_newer_backup_is_merged_back_into_the_log(tmp_path):
    (tmp_path / lc.FILE_NAME).write_bytes(lc._encrypt(KEY, {"2026-11-10": {"a": 2.0}}))
    (tmp_path / (lc.FILE_NAME + ".corrupt")).write_bytes(lc._encrypt(KEY, {"2026-11-09": {"a": 1.0}}))
    assert lc.record(tmp_path, "2026-11-10", {"a": 2.0}, KEY) is True
    assert lc.read(tmp_path, KEY) == {"2026-11-09": {"a": 1.0}, "2026-11-10": {"a": 2.0}}
    assert [p.name for p in tmp_path.iterdir()] == [lc.FILE_NAME]


def test_intraday_points_without_a_usable_time_or_shape_are_ignored():
    doc = {"points": ["x", {"ts": "nonsense", "sell": 5}, {"ts": "2026-11-17T10:00:00", "sell": 6},
                      {"ts": "2026-11-17T10:00:00Z", "sell": 100}]}
    assert ln._change("usd", 110.0, {}, "2026-11-18", lambda logical: doc) == 10.0


class Answer:
    status_code = 200


def test_without_an_injected_sender_the_requests_library_is_used(tmp_path, monkeypatch):
    import requests
    calls = []
    monkeypatch.setattr(requests, "post", lambda url, **kw: calls.append((url, kw["timeout"])) or Answer())
    env = {"LIVE_NOTIFY_SECRET": "s", "GHEYMAT_SERVER_ALERTS": "on"}
    assert ln.run(env, str(tmp_path), [{"code": "usd", "sell": 1.0}], {}, "2026-11-18", "t", quiet)
    snapshot = {"fetchedAt": "t", "rates": [{"code": "usd", "sell": 1.0}]}
    assert ln.run_alerts(env, tmp_path, 0, quiet, load_latest=lambda dist: snapshot)
    assert calls == [(ln.DEFAULT_URL, 10), (ln.ALERTS_URL, (3, 5))]


def test_a_refused_alert_check_is_reported(tmp_path):
    class Refused:
        status_code = 503

    logs = []
    env = {"LIVE_NOTIFY_SECRET": "s", "GHEYMAT_SERVER_ALERTS": "on"}
    assert ln.run_alerts(env, tmp_path, 0, logs.append, lambda url, **kw: Refused(),
                         lambda dist: {"fetchedAt": "t", "rates": []}) is False
    assert logs == ["alerts-notify: not accepted (503)"]


def test_a_failed_notify_state_write_leaves_no_temporary_file(tmp_path, monkeypatch):
    logs = []
    monkeypatch.setattr(ln.os, "replace", refuse)
    assert ln.run({"LIVE_NOTIFY_SECRET": "s"}, str(tmp_path), [{"code": "usd", "sell": 1.0}], {}, "2026-11-18",
                  "t", logs.append, lambda url, **kw: Answer()) is False
    assert logs == ["live-notify: skipped (OSError)"]
    assert list(tmp_path.iterdir()) == []


def test_a_short_sealed_report_is_refused(tmp_path, capsys):
    private = tmp_path / "k"
    night_export.keygen(private)
    short = base64.b64encode(bytes(night_export.PUBLIC_LEN + night_export.NONCE_LEN))
    with pytest.raises(ValueError, match="short"):
        night_export.decrypt_report(private.read_bytes(), short)


def test_a_failed_report_write_leaves_no_plaintext_behind(tmp_path, monkeypatch, capsys):
    import accuracy_report
    private = tmp_path / "k"
    public = night_export.keygen(private)
    sealed = tmp_path / "r.bin"
    sealed.write_bytes(accuracy_report.encrypt_report(public, b"body"))
    monkeypatch.setattr(night_export.os, "replace", refuse)
    assert night_export.main(["decrypt", "--private", str(private), "--in", str(sealed),
                              "--out", str(tmp_path / "plain")]) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["k", "r.bin"]
    assert "OSError" in capsys.readouterr().err


def coins(sell, buy=None):
    return {"buy": buy, "sell": sell}


def test_a_stored_close_without_any_price_is_not_published():
    records = [{"date": "2026-11-01", "codes": {"azadi": coins(None), "gram": {"price": -1}, "emami": coins(None, 5)}}]
    out = mc.closed_points(records, "2026-11-02")
    assert out["azadi"] == [] and out["gram"] == []
    assert out["emami"] == [{"date": "2026-11-01", "price": 5.0, "buy": 5, "sell": None}]


def test_live_values_ignore_rows_without_prices():
    rows = ["x", {"code": "azadi", "kind": "coin", "buy": None, "sell": 0},
            {"code": "azadi", "kind": "other", "sell": 5}]
    assert mc.live_values(rows) == {}
    assert mc.live_values(None) == {}


def test_a_history_failure_never_stops_the_publish(tmp_path):
    logs = []
    store = type("Broken", (), {"load": staticmethod(refuse)})
    assert mc.run(str(tmp_path), [{"code": "gram", "kind": "gold", "price": 1.0}], datetime.now(timezone.utc),
                  quiet, quiet, logs.append, store) == 0
    assert logs == ["history: gold and coin closes skipped: OSError"]


def archive_day(sell):
    return {"azadi": {"buy": sell - 1, "sell": sell}}


def test_coin_source_keys_are_read_from_a_dated_file(tmp_path, capsys):
    source = tmp_path / "source.json"
    key = mc.SOURCE_KEYS["azadi"]
    days = {f"2026/11/0{n}": {key: {"buy": 99, "sell": 100 + n}} for n in range(1, 4)}
    days["not-a-day"] = {key: {"sell": 1}}
    days["2026/11/04"] = "junk"
    source.write_text(json.dumps(days), encoding="utf-8")
    state, daily = tmp_path / "state", tmp_path / "daily.json"
    assert mc.main(["--source", str(source), "--state-dir", str(state), "--daily-out", str(daily)]) == 0
    assert "kept 3 days, dropped 0 coin days" in capsys.readouterr().out
    assert [r["date"] for r in archive_store.load(state, mc.BACKFILL_NAME)] == [
        "2026-11-01", "2026-11-02", "2026-11-03"]
    assert json.loads(daily.read_text(encoding="utf-8"))["codes"]["azadi"]["2026-11-01"] == [99, 101]


def test_rebuilding_world_rates_fails_without_any_download(tmp_path, monkeypatch, capsys):
    archive = tmp_path / "all.json"
    series = [{"ab": "usd", "ps": [{"sp": 100, "ts": "2000-12-05T00:00:00Z"}]}]
    archive.write_text(json.dumps(series), encoding="utf-8")
    out = tmp_path / "world.json"
    argv = ["rebuild", "--fred", str(tmp_path), "--archive", str(archive), "--out", str(out)]
    monkeypatch.setattr("sys.argv", argv)
    assert rebuild.main() == 1
    assert not out.exists()
    (tmp_path / "DEXJPUS.csv").write_text("observation_date,DEXJPUS\n2000-12-05,101\n", encoding="utf-8")
    assert rebuild.main() == 0
    assert json.loads(out.read_text(encoding="utf-8"))["jpy"]["rates"] == {"2000-12-05": 101.0}
    assert capsys.readouterr().out == f"1 series written to {out}\n"
