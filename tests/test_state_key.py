import base64
import json
import pathlib
import re
import sys
from datetime import date, datetime, timezone

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import accuracy_report
import forecast_track as ft
import gheymat_snapshot as snapshot
import headline_log as hl
import lead_samples as ls
import live_close as lc
import news_days
import news_summary

OLD = base64.b64encode(bytes(range(32))).decode()
NEW = base64.b64encode(bytes(range(1, 33))).decode()
THIRD = base64.b64encode(bytes(range(2, 34))).decode()
NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)
ROOT = TOOLS.parent


def env(tmp_path, old=OLD, new=None):
    out = {"GHEYMAT_STATE_DIR": str(tmp_path), "GHEYMAT_PAYLOAD_KEY": old}
    if new is not None:
        out["GHEYMAT_STATE_KEY"] = new
    return out


def new_only(tmp_path):
    return {"GHEYMAT_STATE_DIR": str(tmp_path), "GHEYMAT_STATE_KEY": NEW}


def test_state_keys_order_blank_and_malformed(tmp_path):
    old = hl.state_keys(env(tmp_path), b"x")
    both = hl.state_keys(env(tmp_path, new=NEW + "\n"), b"x")
    assert len(old) == 1 and len(both) == 2 and both[1] == old[0] and both[0] != old[0]
    assert hl.state_keys(env(tmp_path, new=""), b"x") == old
    assert hl.state_keys(env(tmp_path, new="not-a-key"), b"x") == ()
    assert hl.state_keys({}, b"x") == ()
    assert hl.state_keys(env(tmp_path), b"y") != old


def test_headline_log_migrates_every_row(tmp_path):
    rows = [{"id": f"{i:016x}", "title": f"t{i}"} for i in range(5)]
    hl.collect(rows[:4], env(tmp_path), NOW, lambda _: None)
    hl.collect(rows[4:], env(tmp_path, new=NEW), NOW, lambda _: None)
    kept = hl.read_rows(tmp_path, hl.state_keys(new_only(tmp_path)))
    assert [r["id"] for r in kept] == [r["id"] for r in rows]
    assert not list(tmp_path.glob("*.unreadable"))


def test_headline_log_reads_old_rows_with_the_new_key_set(tmp_path):
    hl.collect([{"id": "a" * 16, "title": "t"}], env(tmp_path), NOW, lambda _: None)
    assert len(hl.read_rows(tmp_path, hl.state_keys(env(tmp_path, new=NEW)))) == 1


def test_forecast_track_migrates_every_record(tmp_path):
    records = [{"date": f"2026-10-{d:02d}", "codes": {}} for d in range(1, 8)]
    path = tmp_path / ft.FILE_NAME
    path.write_bytes(ft._encrypt(hl.state_keys(env(tmp_path), ft.INFO), records))
    state = ft.open_state(tmp_path, lambda _: None, env(tmp_path, new=NEW))
    assert state["loaded"] == 7 and state["changed"]
    assert ft.flush(state, lambda _: None)
    assert ft._decrypt(hl.state_keys(new_only(tmp_path), ft.INFO), path.read_bytes()) == records
    again = ft.open_state(tmp_path, lambda _: None, env(tmp_path, new=NEW))
    assert not again["changed"]


@pytest.mark.parametrize("new", [THIRD, "not-a-key"])
def test_forecast_track_is_never_lost_to_a_wrong_key(tmp_path, new):
    path = tmp_path / ft.FILE_NAME
    records = [{"date": "2026-10-01", "codes": {}}]
    path.write_bytes(ft._encrypt(hl.state_keys(new_only(tmp_path), ft.INFO), records))
    before = path.read_bytes()
    state = ft.open_state(tmp_path, lambda _: None, env(tmp_path, new=new))
    ft.flush(state, lambda _: None)
    kept = path.read_bytes() if path.read_bytes() == before else (tmp_path / (ft.FILE_NAME + ".corrupt")).read_bytes()
    assert kept == before


def test_live_close_migrates_even_when_prices_are_unchanged(tmp_path):
    old = lc.derive_key(env(tmp_path))
    for day in ("2026-11-07", "2026-11-08"):
        assert lc.record(tmp_path, day, {"usd": 100.0}, old)
    assert lc.record(tmp_path, "2026-11-08", {"usd": 100.0}, lc.derive_key(env(tmp_path, new=NEW)))
    assert set(lc.read(tmp_path, lc.derive_key(new_only(tmp_path)))) == {"2026-11-07", "2026-11-08"}
    assert not lc.record(tmp_path, "2026-11-08", {"usd": 100.0}, lc.derive_key(env(tmp_path, new=NEW)))


def track_run(tmp_path, seen, day=None):
    state = ft.open_state(tmp_path, lambda _: None, seen)
    if day:
        state["records"][day] = {"date": day, "codes": {}}
        state["changed"] = True
    ft.flush(state, lambda _: None)


@pytest.mark.parametrize("gap_day", ["2026-10-09", None])
def test_forecast_track_recovers_after_a_run_without_the_key(tmp_path, gap_day):
    for day in ("2026-10-01", "2026-10-02"):
        track_run(tmp_path, env(tmp_path, new=NEW), day)
    track_run(tmp_path, env(tmp_path), gap_day)
    track_run(tmp_path, env(tmp_path, new=NEW))
    kept = ft._decrypt(hl.state_keys(new_only(tmp_path), ft.INFO), (tmp_path / ft.FILE_NAME).read_bytes())
    assert [r["date"] for r in kept] == sorted(filter(None, ["2026-10-01", "2026-10-02", gap_day]))
    assert not (tmp_path / (ft.FILE_NAME + ".corrupt")).exists()


def test_live_close_recovers_after_a_run_without_the_key(tmp_path):
    for day in ("2026-11-06", "2026-11-07"):
        lc.record(tmp_path, day, {"usd": 1.0}, lc.derive_key(env(tmp_path, new=NEW)), lambda _: None)
    lc.record(tmp_path, "2026-11-08", {"usd": 2.0}, lc.derive_key(env(tmp_path)), lambda _: None)
    lc.record(tmp_path, "2026-11-09", {"usd": 3.0}, lc.derive_key(env(tmp_path, new=NEW)), lambda _: None)
    assert sorted(lc.read(tmp_path, lc.derive_key(new_only(tmp_path)))) == [f"2026-11-0{d}" for d in (6, 7, 8, 9)]
    assert not (tmp_path / (lc.FILE_NAME + ".corrupt")).exists()


def test_headline_log_recovers_after_a_run_without_the_key(tmp_path):
    for i, seen in enumerate((env(tmp_path, new=NEW), env(tmp_path), env(tmp_path, new=NEW))):
        hl.collect([{"id": f"{i:016x}", "title": "t"}], seen, NOW, lambda _: None)
    kept = hl.read_rows(tmp_path, hl.state_keys(new_only(tmp_path)))
    assert [r["id"] for r in kept] == [f"{i:016x}" for i in range(3)]
    assert not list(tmp_path.glob("*.unreadable"))


def test_lead_samples_recover_after_a_run_without_the_key(tmp_path):
    sample = lambda t: [{"series": "s", "t": t, "got": t, "value": 1.0}]
    for t, seen in enumerate((env(tmp_path, new=NEW), env(tmp_path), env(tmp_path, new=NEW))):
        ls.append(tmp_path, ls.DAY_FILE, sample(t), ls.derive_key(seen))
    assert [r["t"] for r in ls.read(tmp_path, ls.DAY_FILE, ls.derive_key(new_only(tmp_path)))] == [0, 2]


def test_lead_samples_migrate_every_sample(tmp_path):
    samples = [{"series": "s", "t": t, "got": t, "value": 1.0} for t in (1, 2, 3)]
    ls.append(tmp_path, ls.DAY_FILE, samples[:2], ls.derive_key(env(tmp_path)))
    ls.append(tmp_path, ls.DAY_FILE, samples[2:], ls.derive_key(env(tmp_path, new=NEW)))
    assert [r["t"] for r in ls.read(tmp_path, ls.DAY_FILE, ls.derive_key(new_only(tmp_path)))] == [1, 2, 3]


def use(monkeypatch, seen):
    monkeypatch.delenv("GHEYMAT_STATE_KEY", raising=False)
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY", raising=False)
    for name, value in seen.items():
        monkeypatch.setenv(name, value)


def test_price_guard_state_moves_to_the_new_key(tmp_path, monkeypatch):
    state = {"usd": {"last": 1.0}}
    use(monkeypatch, env(tmp_path))
    snapshot.save_guard_state(snapshot.load_guard_state()[0], state)
    use(monkeypatch, env(tmp_path, new=NEW))
    store, loaded = snapshot.load_guard_state()
    assert loaded == state
    snapshot.save_guard_state(store, loaded)
    use(monkeypatch, new_only(tmp_path))
    assert snapshot.load_guard_state()[1] == state


def test_price_guard_state_is_left_alone_by_a_malformed_key(tmp_path, monkeypatch):
    use(monkeypatch, env(tmp_path))
    snapshot.save_guard_state(snapshot.load_guard_state()[0], {"usd": {"last": 1.0}})
    before = (tmp_path / snapshot.GUARD_FILE).read_bytes()
    use(monkeypatch, env(tmp_path, new="not-a-key"))
    assert snapshot.load_guard_state() == (None, {})
    assert (tmp_path / snapshot.GUARD_FILE).read_bytes() == before


def test_accuracy_report_reads_both_generations(tmp_path):
    entry = {"actual": 2.0, "hit": True, "low": 1.0, "high": 3.0}
    records = [{"date": "2026-10-01", "codes": {"usd": entry}}]
    old = hl.state_keys(env(tmp_path), ft.INFO)
    (tmp_path / ft.FILE_NAME).write_bytes(ft._encrypt(old, records))
    lc.record(tmp_path, "2026-11-08", {"usd": 100.0}, lc.derive_key(env(tmp_path)))
    for seen in (env(tmp_path, new=NEW),):
        assert accuracy_report.track_stats(tmp_path, seen)["scored"] == 1
        assert accuracy_report.live_closes(tmp_path, seen)


def news_item(i):
    return {"id": f"n{i}", "url": f"https://a.example/{i}", "source": "Source A", "publishedAt": "2026-11-09T08:00:00Z",
            "title": f"Headline {i}", "lang": "en", "en": "English", "fa": "فارسی", "effect": None, "tagger": None}


class Store:
    def __init__(self):
        self.docs = {}

    def write(self, logical, obj):
        self.docs[logical] = json.loads(json.dumps(obj))

    def load(self, logical):
        return self.docs.get(logical)


def plain_day_file(tmp_path, items):
    path = tmp_path / "archive" / "news_days.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"date": "2026-11-09", "items": items}]))
    return path


def stored_ids(doc):
    return {i["id"] for d in doc["days"] for i in d["items"]}


@pytest.mark.parametrize("new", [None, NEW])
def test_news_day_file_is_encrypted_and_the_plain_one_removed(tmp_path, new):
    plain = plain_day_file(tmp_path, [news_item(1), news_item(2)])
    news_days.update(Store().write, Store().load, str(tmp_path), None, NOW, lambda _: None, env=env(tmp_path, new=new))
    assert not plain.exists()
    raw = b"".join(p.read_bytes() for p in (tmp_path / "archive").iterdir())
    assert b"Headline" not in raw and b"example" not in raw
    store = Store()
    news_days.update(store.write, store.load, str(tmp_path), {"items": [news_item(3)]}, NOW, lambda _: None,
                     env=env(tmp_path, new=new))
    assert stored_ids(store.docs[news_days.LOGICAL]) == {"n1", "n2", "n3"}


def test_news_day_file_moves_to_the_new_key(tmp_path):
    news_days.update(Store().write, Store().load, str(tmp_path), {"items": [news_item(1)]}, NOW, lambda _: None,
                     env=env(tmp_path))
    news_days.update(Store().write, Store().load, str(tmp_path), None, NOW, lambda _: None, env=env(tmp_path, new=NEW))
    store = Store()
    news_days.update(store.write, store.load, str(tmp_path), None, NOW, lambda _: None, env=new_only(tmp_path))
    assert stored_ids(store.docs[news_days.LOGICAL]) == {"n1"}


def test_news_day_file_without_a_key_keeps_the_old_file_and_writes_no_text(tmp_path):
    plain = plain_day_file(tmp_path, [news_item(1)])
    store = Store()
    news_days.update(store.write, store.load, str(tmp_path), {"items": [news_item(2)]}, NOW, lambda _: None, env={})
    assert stored_ids(store.docs[news_days.LOGICAL]) == {"n1", "n2"}
    assert [p.name for p in (tmp_path / "archive").iterdir()] == [plain.name]
    assert "n2" not in plain.read_text()


def test_unreadable_news_day_file_is_kept_aside(tmp_path):
    news_days.update(Store().write, Store().load, str(tmp_path), {"items": [news_item(1)]}, NOW, lambda _: None,
                     env=new_only(tmp_path))
    before = next((tmp_path / "archive").iterdir()).read_bytes()
    news_days.update(Store().write, Store().load, str(tmp_path), {"items": [news_item(2)]}, NOW, lambda _: None,
                     env=env(tmp_path, new=THIRD))
    assert before in [p.read_bytes() for p in (tmp_path / "archive").iterdir()]


SUMMARY = {"generatedAt": "2026-11-09T11:00:00Z", "points": [{"en": "Talks stall", "fa": "x"}]}


@pytest.mark.parametrize("new", [None, NEW])
def test_summary_state_is_encrypted_and_the_plain_one_removed(tmp_path, new):
    plain = tmp_path / "news_summary.json"
    plain.write_text(json.dumps({"summary": SUMMARY, "stories": "mark"}))
    assert news_summary.current(str(tmp_path), NOW, env=env(tmp_path, new=new)) == SUMMARY
    assert not plain.exists()
    assert b"Talks" not in (tmp_path / news_summary.STATE_FILE).read_bytes()
    assert news_summary.current(str(tmp_path), NOW, env=env(tmp_path, new=new)) == SUMMARY


def test_summary_is_removed_in_clear_even_without_stories(tmp_path):
    plain = tmp_path / "news_summary.json"
    plain.write_text(json.dumps({"summary": SUMMARY}))
    news_summary.update(str(tmp_path), [], NOW, env(tmp_path))
    assert not plain.exists()


def test_summary_marker_does_not_depend_on_the_api_key(tmp_path, monkeypatch):
    monkeypatch.setattr(news_summary, "build", lambda obj, stories, now: {"generatedAt": "2026-11-09T12:00:00Z", "points": []})
    monkeypatch.setattr(news_summary, "ask", lambda *a: {})
    marks = []
    for name, api in (("a", "one"), ("b", "two")):
        news_summary.update(str(tmp_path / name), [{"id": "1"}], NOW, {**env(tmp_path), "ANTHROPIC_API_KEY": api},
                            http=object(), log=lambda _: None)
        marks.append(news_summary.read_state(str(tmp_path / name), env(tmp_path))["stories"])
    assert marks[0] == marks[1]


def workflow(name):
    return (ROOT / ".github" / "workflows" / name).read_text()


def test_every_workflow_that_reads_state_gets_the_state_key():
    line = "GHEYMAT_STATE_KEY: ${{ secrets.GHEYMAT_STATE_KEY }}"
    readers = []
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        text = path.read_text()
        if ".feed-state" in text:
            readers.append(path.name)
            assert text.count("GHEYMAT_PAYLOAD_KEY: ${{") == text.count(line) >= 1, path.name
        else:
            assert "GHEYMAT_STATE_KEY" not in text, path.name
    assert sorted(readers) == ["gheymat-latest.yml", "news-eval.yml", "report.yml"]
