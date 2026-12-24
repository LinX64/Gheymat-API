import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import next_day_range as nd


def test_the_share_of_prices_that_changed():
    a, b, c = (date(2026, 1, d) for d in (3, 4, 5))
    closes = {"x": {a: 1.0, b: 1.0, c: 2.0}, "y": {a: 1.0, b: 2.0, c: 3.0}}
    assert nd.changed_shares(closes, ["x", "y"]) == {b: 0.5, c: 1.0}


def test_the_log_shows_only_a_status(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source, lines = tmp_path / "in.json", []
    source.write_text("[]")
    key = "CQ" + "A" * 41 + "="
    assert nd.main(["check", str(source)], {nd.OWNER_KEY: key}, lines.append) == 1
    assert lines[0].startswith("study: failed (") and lines[1].startswith("study: check sealed 1 seconds ")
    assert (tmp_path / ".study-out/check/owner/result.bin").is_file()
    assert json.loads(source.read_text()) == []
