import hashlib
import io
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
    out = lr.score([second, first], full, [])
    assert out["all"]["days"] == 1 and out["all"]["codeDays"] == 4
    assert out["files"][0]["stored"] == first["stored"] and out["files"][0]["target"] == "2026-12-19"
    assert out["basisGap"] == pytest.approx(0)
    late = lr.score([sealed_doc(full, "2026-12-19T04:30:00Z")], full, [])
    assert late["late"] == ["2026-12-17"] and late["all"]["days"] == 0


def test_a_day_without_a_close_waits(full):
    assert lr.score([sealed_doc(full, "2026-12-17T20:10:00Z")], until(full, THURSDAY), [])["files"] == []


KEY = (b"k" * 32,)
SOON, LATER = tehran(date(2026, 12, 25), 0, 14), tehran(date(2026, 12, 28), 0, 14)


def zipped(raw):
    found = io.BytesIO()
    with zipfile.ZipFile(found, "w") as z:
        z.writestr("ranges.bin", raw)
    return found.getvalue()


class Hub:
    def __init__(self, *files, owner=1):
        self.files, self.owner = files, owner

    def get(self, path, **_):
        class Reply:
            content = zipped(self.files[int(path[-1])]) if path.startswith("https://") else b""
            items = [{"id": i, "expired": raw is None, "created_at": f"2026-12-{17 + i}T20:10:00Z",
                      "archive_download_url": f"https://x/{i}",
                      "workflow_run": {"head_repository_id": self.owner, "repository_id": 1}}
                     for i, raw in enumerate(self.files)]

            def json(self):
                return {"artifacts": self.items}

        return Reply()


def small(basis):
    return {"basis": basis, "made": "x", "codes": {}}


def test_each_file_carries_the_earlier_forecasts_and_their_hashes():
    first = lr.packed(small("2026-12-17"), [], [], KEY)
    record, problems, broken = lr.earlier_record(Hub(first), KEY, SOON)
    second = lr.packed(small("2026-12-19"), record, problems, KEY)
    record, problems, broken = lr.earlier_record(Hub(None, second), KEY, LATER)
    assert [d["basis"] for d in lr.first_of_each_day(record)] == ["2026-12-17", "2026-12-19"]
    assert {d["sha256"] for d in record} == {hashlib.sha256(raw).hexdigest() for raw in (first, second)}
    assert record[0]["stored"] == "2026-12-17T20:10:00Z" and not problems and not broken


def test_files_from_other_repositories_are_ignored():
    raw = lr.packed(small("2026-12-17"), [], [], KEY)
    assert lr.earlier_record(Hub(raw, owner=2), KEY, SOON) == ([], [], False)


def test_a_missing_record_is_a_problem_once_the_first_day_has_opened():
    assert lr.earlier_record(Hub(), KEY, SOON) == ([], [], False)
    for hub in (Hub(), Hub(None)):
        record, problems, broken = lr.earlier_record(hub, KEY, LATER)
        assert not record and broken and [p["what"] for p in problems] == ["missing"]


def test_a_broken_file_is_reported_once_as_new_and_then_kept(monkeypatch):
    monkeypatch.setattr(lr, "pause", lambda _: None)
    good = lr.packed(small("2026-12-18"), [], [], KEY)
    record, problems, broken = lr.earlier_record(Hub(b"damaged", good), KEY, LATER)
    assert len(record) == 1 and broken and problems[0]["what"] == "broken"
    after = lr.packed(small("2026-12-19"), record, problems, KEY)
    record, problems, broken = lr.earlier_record(Hub(b"damaged", good, after), KEY, LATER)
    assert len(record) == 2 and not broken and len(problems) == 1
    assert lr.earlier_record(Hub(None, None, after), KEY, LATER)[1] == problems


def test_an_open_day_without_a_forecast_is_counted_in_every_score(full, monkeypatch):
    monkeypatch.setattr(lr, "RECORD_START", WEDNESDAY)
    out = lr.score([sealed_doc(full, "2026-12-17T20:10:00Z")], full, [{"what": "missing", "file": None}])
    assert out["openDaysWithoutForecast"] == ["2026-12-17", "2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23"]
    for name in ("all", "coins", "currencies"):
        assert (out[name]["days"], out[name]["openDays"], out[name]["openDaysWithoutForecast"]) == (1, 6, 5)
    assert out["problems"]
    empty = lr.score([], full, [])
    assert empty["all"]["openDaysWithoutForecast"] == 6 and empty["all"]["days"] == 0


def test_misses_above_and_below_are_apart():
    bands = {name: (-0.1, 0.1) for name in nd.NAMES}
    rows = [{"day": day, "moved": moved, "bands": bands} for day, moved in
            ((WEDNESDAY, 0.2), (WEDNESDAY, 0.0), (THURSDAY, -0.2), (THURSDAY, -0.3))]
    assert lr.misses(rows)["follows"] == {"above": {"codeDays": 1, "share": 0.25},
                                          "below": {"codeDays": 2, "share": 0.5}}


@pytest.mark.parametrize("files, now, code, status", [
    ((), SOON, 0, "ok"), ((), LATER, 1, "has a new problem")])
def test_a_forecast_is_still_sealed_when_the_record_has_a_problem(tmp_path, monkeypatch, files, now, code, status):
    monkeypatch.chdir(tmp_path)
    made, lines = {**small("2026-12-24"), "codes": {}}, []
    monkeypatch.setattr(lr, "GitHub", lambda env: Hub(*files))
    monkeypatch.setattr(lr, "published", lambda hub: lambda logical: {"codes": {"usd": {"2026-12-23": [None, 1]}}})
    monkeypatch.setattr(lr, "evening_prices", lambda doc, after: {})
    monkeypatch.setattr(lr, "forecast", lambda *_: made)
    monkeypatch.setattr(lr.headline_log, "state_keys", lambda env, info: KEY)
    assert lr.live({}, lines.append, now, True) == code
    assert lines[0] == f"ranges: earlier record {status}" and lines[1].startswith("ranges: sealed sha256 ")
    assert (tmp_path / ".live-out/ranges.bin").is_file()


def test_the_next_opening_skips_friday():
    assert lr.next_opening(THURSDAY) == tehran(SATURDAY, 8) and lr.next_opening(SATURDAY).day == 20
    assert lr.next_opening(WEDNESDAY) - tehran(WEDNESDAY, 8) == timedelta(days=1)


def test_the_live_job_is_started_by_hand_and_shares_nothing_with_publishing():
    text = (ROOT / ".github/workflows/range-live.yml").read_text()
    assert "schedule" not in text and "actions/cache" not in text and "push:" not in text and "write" not in text
    assert "group: range-live\n" in text and "timeout-minutes: 5\n" in text
    assert "STATE_KEY" not in text and "SIGNING_KEY" not in text


def look_rows(count, inside, wide=0.03):
    return [{"code": "usd", "day": date(2026, 12, 27) + timedelta(days=i), "moved": 0.001 if i < inside else 0.02,
             "state": "mid", "still": False, "straight": True,
             "bands": {"follows": [-0.01, 0.01], "fixed": [-wide, wide], "even": [-wide, wide]}} for i in range(count)]


def test_a_look_waits_for_its_days_and_then_never_changes():
    assert lr.looks(look_rows(23, 19)) == {"countedDays": 23}
    first = lr.looks(look_rows(24, 19))
    later = lr.looks(look_rows(24, 19) + [{**r, "day": r["day"] + timedelta(days=24)} for r in look_rows(30, 0)])
    assert first["look24"] == later["look24"] and first["look24"]["passes"]
    assert later["countedDays"] == 54 and "look100" not in later


def test_a_look_fails_outside_the_limits_or_without_a_gain():
    assert not lr.looks(look_rows(24, 24))["look24"]["passes"]
    assert not lr.looks(look_rows(24, 17))["look24"]["passes"]
    assert not lr.looks(look_rows(24, 19, wide=0.0101))["look24"]["passes"]


def test_days_after_a_closed_day_do_not_count():
    rows = look_rows(24, 19)
    assert lr.looks([*rows, {**rows[0], "day": date(2026, 12, 26), "straight": False}]) == lr.looks(rows)
