import hashlib
import io
import json
import sys
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research"), str(ROOT / "research/tests")]
import live_ranges as lr
from test_next_day_range import made_up

nd = lr.nd
WEDNESDAY, THURSDAY, SATURDAY = (date(2026, 12, d) for d in (16, 17, 19))


def tehran(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=lr.TEHRAN)


@pytest.fixture(scope="module")
def full():
    return made_up(True)


@pytest.fixture(autouse=True)
def fewer_draws(monkeypatch):
    monkeypatch.setattr(nd, "DRAWS", 200)


def until(codes, day):
    return {c: {d: v for d, v in s.items() if d <= day.isoformat()} for c, s in codes.items()}


def evenings(codes, day, hour=23, minute=31):
    return {c: {day: (s[day.isoformat()][1], tehran(day, hour, minute))} for c, s in codes.items()}


def test_evening_prices_keep_the_last_price_of_each_local_day():
    doc = {"points": [{"ts": "2026-12-16T20:01:00Z", "sell": 5, "buy": 4}, {"ts": "2026-12-16T09:00:00Z", "sell": 3},
                      {"ts": "2026-12-16T20:31:00Z", "sell": None, "buy": None, "price": 7.0},
                      {"ts": "2026-12-15T09:00:00Z", "sell": 1}]}
    found = lr.evening_prices(doc, date(2026, 12, 15))
    assert {d: p for d, (p, _) in found.items()} == {WEDNESDAY: 5.0, THURSDAY: 7.0}


@pytest.mark.parametrize("now, minute, sealed", [
    (tehran(THURSDAY, 23, 40), 31, True), (tehran(SATURDAY, 7, 59), 31, True),
    (tehran(SATURDAY, 8, 0), 31, False), (tehran(THURSDAY, 23, 40), 2, False)])
def test_ranges_are_sealed_only_after_the_last_evening_price_and_before_opening(full, now, minute, sealed):
    made = lr.forecast(until(full, WEDNESDAY), evenings(full, THURSDAY, minute=minute), now)
    assert (made is not None) is sealed


def test_a_live_range_is_the_range_the_study_would_give(full):
    made = lr.forecast(until(full, WEDNESDAY), evenings(full, THURSDAY), tehran(THURSDAY, 23, 40))
    closes = nd.closes_of(full)
    row = next(r for r in nd.code_rows(("usd", closes["usd"], nd.open_days(closes)))["rows"] if r["day"] == SATURDAY)
    assert made["basis"] == "2026-12-17"
    assert {k: tuple(v) for k, v in made["codes"]["usd"]["bands"].items()} == row["bands"]
    assert made["codes"]["usd"]["state"] == row["state"] and made["codes"]["usd"]["still"] == row["still"]


def sealed_doc(full, stored, basis_shift=1.0):
    made = lr.forecast(until(full, WEDNESDAY), evenings(full, THURSDAY), tehran(THURSDAY, 23, 40))
    for code in made["codes"].values():
        code["basis"] *= basis_shift
    return {**made, "stored": stored, "sha256": "x"}


def test_only_the_first_file_of_a_day_counts_and_late_files_do_not(full):
    first, second = sealed_doc(full, "2026-12-17T20:10:00Z"), sealed_doc(full, "2026-12-17T20:20:00Z", 3.0)
    out = lr.score([second, first], full)
    assert out["all"]["days"] == 1 and out["all"]["codeDays"] == 4
    assert out["files"][0]["stored"] == first["stored"] and out["files"][0]["target"] == "2026-12-19"
    assert out["basisGap"] == pytest.approx(0)
    late = lr.score([sealed_doc(full, "2026-12-19T04:30:00Z")], full)
    assert late["late"] == ["2026-12-17"] and late["all"]["days"] == 0


def test_a_day_without_a_close_waits(full):
    assert lr.score([sealed_doc(full, "2026-12-17T20:10:00Z")], until(full, THURSDAY))["files"] == []


class Hub:
    def __init__(self, raw):
        self.raw = raw

    def get(self, path, **_):
        class Reply:
            content = b""

            def json(self):
                runs = {"head_repository_id": 1, "repository_id": 1}, {"head_repository_id": 2, "repository_id": 1}
                return {"artifacts": [{"expired": False, "workflow_run": run, "archive_download_url": "https://x",
                                       "created_at": "2026-12-17T20:10:00Z"} for run in runs]}

        reply = Reply()
        if path == "https://x":
            packed = io.BytesIO()
            with zipfile.ZipFile(packed, "w") as z:
                z.writestr("ranges.bin", self.raw)
            reply.content = packed.getvalue()
        return reply


def test_files_from_other_repositories_are_ignored():
    raw = lr.headline_log.seal((b"k" * 32,), json.dumps({"basis": "2026-12-17"}).encode())
    found, = lr.earlier_files(Hub(raw), (b"k" * 32,))
    assert found["basis"] == "2026-12-17" and found["sha256"] == hashlib.sha256(raw).hexdigest()


def test_the_next_opening_skips_friday():
    assert lr.next_opening(THURSDAY) == tehran(SATURDAY, 8) and lr.next_opening(SATURDAY).day == 20
    assert lr.next_opening(WEDNESDAY) - tehran(WEDNESDAY, 8) == timedelta(days=1)


def test_the_live_job_is_started_by_hand_and_shares_nothing_with_publishing():
    text = (ROOT / ".github/workflows/range-live.yml").read_text()
    assert "schedule" not in text and "actions/cache" not in text and "push:" not in text and "write" not in text
    assert "group: range-live\n" in text and "timeout-minutes: 5\n" in text
    assert "STATE_KEY" not in text and "SIGNING_KEY" not in text
