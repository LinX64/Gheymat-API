import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import archive_store as a


def test_roundtrip_and_dedupe(tmp_path):
    assert a.load(tmp_path, "news") == []
    assert a.append(tmp_path, "news", {"date": "2026-11-02", "up": 1})
    assert a.append(tmp_path, "news", {"date": "2026-11-01", "up": 2})
    assert a.append(tmp_path, "news", {"date": "2026-11-02", "up": 5})
    recs = a.load(tmp_path, "news")
    assert [r["date"] for r in recs] == ["2026-11-01", "2026-11-02"]
    assert recs[1]["up"] == 5
    assert list((tmp_path / "archive").glob(".tmp-*")) == []


def test_corrupt_file_starts_empty_and_logs(tmp_path):
    p = tmp_path / "archive" / "news.json"
    p.parent.mkdir()
    p.write_text("{not json")
    logs = []
    assert a.load(tmp_path, "news", logs.append) == []
    assert logs
    assert a.append(tmp_path, "news", {"date": "2026-11-01"}, logs.append)
    assert len(a.load(tmp_path, "news")) == 1
    assert (tmp_path / "archive" / "news.json.corrupt").read_text() == "{not json"


def test_never_shrinks(tmp_path):
    for d in ("2026-11-01", "2026-11-02"):
        a.append(tmp_path, "news", {"date": d})
    before = (tmp_path / "archive" / "news.json").read_bytes()
    assert not a.write(tmp_path, "news", [{"date": "2026-11-01"}], 2, lambda m: None)
    assert (tmp_path / "archive" / "news.json").read_bytes() == before
    assert a.write(tmp_path, "news", [{"date": "2026-11-01"}, {"date": "2026-11-02"}], 2)


def test_bad_inputs(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        a.append(tmp_path, "news", {"up": 1})
    with pytest.raises(ValueError):
        a.load(tmp_path, "../x")


def test_ignored_by_assemble_site():
    import assemble_site
    assert "archive" in assemble_site.DROP


@pytest.mark.parametrize("fsync,synced", [(False, 0), (True, 1)])
def test_write_atomic_replaces_with_an_owner_only_file(tmp_path, monkeypatch, fsync, synced):
    calls = []
    monkeypatch.setattr(a.os, "fsync", calls.append)
    target = tmp_path / "state.bin"
    target.write_bytes(b"old")
    a.write_atomic(target, b"new", fsync=fsync)
    assert target.read_bytes() == b"new"
    assert target.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["state.bin"]
    assert len(calls) == synced


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_write_atomic_failure_keeps_the_old_file(tmp_path, monkeypatch, error):
    def boom(*_args):
        raise error("stop")

    target = tmp_path / "state.bin"
    target.write_bytes(b"old")
    monkeypatch.setattr(a.os, "replace", boom)
    with pytest.raises(error):
        a.write_atomic(target, b"new")
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["state.bin"]
