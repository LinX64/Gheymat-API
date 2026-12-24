import base64
import hashlib
import io
import json
import random
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import requests

import day_record as dr
import headline_log

ENV = {"GHEYMAT_STATE_KEY": base64.b64encode(b"s" * 32).decode()}
KEYS = headline_log.state_keys(ENV, dr.INFO)
MONDAY, WEDNESDAY, THURSDAY = date(2026, 12, 21), date(2026, 12, 23), date(2026, 12, 24)


def tehran(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=dr.TEHRAN)


def stamp(day, hour, minute=0):
    return tehran(day, hour, minute).astimezone(dr.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def point(day, hour, price, minute=0):
    return {"ts": stamp(day, hour, minute), "buy": price - 1, "sell": price, "price": price}


def write(logical, doc):
    path = dr.DIST / logical
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def headline(day, hour, ident):
    headline_log.append(dr.STATE, [{"id": ident, "first_seen": stamp(day, hour), "title": "words", "category": "c",
                                    "model_effect": "up", "model_confidence": 0.9}],
                        headline_log.state_keys(ENV))


def intraday(code, days, level):
    evening = 20 if code in dr.METALS else 17
    points = [point(d, hour, level + d.day * 10 + hour, 0) for d in days for hour in (10, evening, 23)]
    write(f"v1/intraday/{code}", {"code": code, "points": points})


def forecast_doc(generated):
    return {"method": "m", "basis": {"date": "2026-12-23", "price": 1}, "target": "t", "generatedAt": generated,
            "low": 1, "likely": 2, "high": 3, "track": []}


@pytest.fixture(autouse=True)
def saved_state(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY", raising=False)
    monkeypatch.setattr(dr, "pause", lambda _: None)
    rng, series = random.Random(1), {}
    codes = ("usd", *dr.fc.COINS)
    for code in codes:
        level, day, series[code] = 100000.0, date(2022, 1, 1), {}
        while day <= date(2026, 12, 20):
            level *= 2.718281828 ** rng.gauss(0, 0.01)
            series[code][day.isoformat()] = [None, round(level)]
            day += timedelta(days=1)
    write("v1/daily.json", {"codes": series})
    for code in dr.CODES:
        intraday(code, (MONDAY, MONDAY + timedelta(days=1), WEDNESDAY), series.get(code, series["usd"])
                 ["2026-12-20"][1])
    for code in dr.CODES:
        write(f"v1/ai/forecast/{code}", forecast_doc(stamp(WEDNESDAY, 20)))
    headline(WEDNESDAY, 12, "today")
    headline(MONDAY, 12, "before")


def zipped(files):
    found = io.BytesIO()
    with zipfile.ZipFile(found, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    return found.getvalue()


class Hub:
    def __init__(self, *archives, owner=1):
        self.archives, self.owner = archives, owner

    def get(self, path, **_):
        hub = self

        class Reply:
            @property
            def content(self):
                found = hub.archives[int(path.rsplit("/", 1)[1])]
                if isinstance(found, Exception):
                    raise found
                return found if isinstance(found, bytes) else zipped(found)

            def json(self):
                return {"artifacts": [{"id": i, "expired": a is None, "created_at": f"2026-12-{10 + i}",
                                       "archive_download_url": f"https://x/{i}",
                                       "workflow_run": {"head_repository_id": hub.owner, "repository_id": 1}}
                                      for i, a in enumerate(hub.archives)]}

        return Reply()


def every(*points):
    return lambda _: ["odd", *({"ab": code, "ps": [*points]} for code in (*dr.CODES, "eur"))]


rows = every(*({"ts": stamp(day, 3), "sp": 5, "bp": 4} for day in (WEDNESDAY, THURSDAY)), {"ts": None})


def seal_day(now, hub=None, fetch=rows):
    lines = []
    assert dr.record(ENV, lines.append, now, hub or Hub(), fetch) == 0
    return lines


def kept():
    return {p.name: p.read_bytes() for p in dr.OUT.glob("*.bin")}


def body(day, files=None):
    return dr.opened((files or kept())[f"{day}.bin"], KEYS)


NIGHT, LAST_TRY = tehran(THURSDAY, 1), tehran(THURSDAY, 5)


def test_one_sealed_file_holds_the_finished_day():
    lines = seal_day(NIGHT)
    assert list(kept()) == ["2026-12-23.bin"]
    found = body(WEDNESDAY)
    assert {code: len(points) for code, points in found["points"].items()} == dict.fromkeys(dr.CODES, 3)
    assert found["closes"]["usd"]["ts"] == stamp(WEDNESDAY, 23) and found["closes"]["emami"]["ts"] == stamp(
        WEDNESDAY, 20)
    assert found["hourly"] == [[stamp(WEDNESDAY, 3), 5, 4]]
    assert found["headlines"] == [{"id": "today", "first_seen": stamp(WEDNESDAY, 12), "category": "c",
                                   "model_effect": "up", "model_confidence": 0.9}]
    assert found["made"] == NIGHT.isoformat() and found["forecasts"]["target"] == "2026-12-24"
    assert found["forecasts"]["late"] is False and found["outcome"] is None
    assert set(found["forecasts"]["codes"]) == {"usd", *dr.fc.COINS}
    assert set(found["forecasts"]["codes"]["usd"]["bands"]) == {"follows", "fixed", "even"}
    assert found["published"]["usd"] == {"method": "m", "basis": {"date": "2026-12-23", "price": 1}, "target": "t",
                                         "generatedAt": stamp(WEDNESDAY, 20), "low": 1, "likely": 2, "high": 3}
    assert found["noHistory"] == ["usdt", "gram"] and not found["problems"] and not found["missedDays"]
    digest = hashlib.sha256(kept()["2026-12-23.bin"]).hexdigest()
    assert lines[-1] == f"day record: sealed sha256 {digest}"
    assert "headlines 1" in lines[-2] and "words" not in str(found) and "words" not in str(lines)


def test_a_forecast_made_after_the_opening_is_marked_late():
    seal_day(tehran(THURSDAY, 15))
    assert body(WEDNESDAY)["forecasts"]["late"] is True


def next_night():
    for code in dr.CODES:
        doc = dr.saved(f"v1/intraday/{code}")
        price = doc["points"][-1]["price"] + 10
        hours = (20, 23) if code in dr.METALS else (23,)
        write(f"v1/intraday/{code}", {"points": [*doc["points"], *(point(THURSDAY, h, price) for h in hours)]})
    return tehran(date(2026, 12, 25), 1)


def test_the_next_day_keeps_the_earlier_bytes_and_adds_the_outcome_and_only_new_history():
    seal_day(NIGHT)
    first = kept()
    night = next_night()
    close = dr.saved("v1/intraday/usd")["points"][-1]["price"]
    seal_day(night, Hub(first))
    assert kept()["2026-12-23.bin"] == first["2026-12-23.bin"]
    found = body(THURSDAY)
    assert found["history"]["usd"] == {"2026-12-24": close}
    made = body(WEDNESDAY)["forecasts"]["codes"]["usd"]["basis"]
    assert found["outcome"]["of"] == "2026-12-23"
    assert found["outcome"]["codes"]["usd"] == {"close": close, "moved": pytest.approx(dr.math.log(close / made))}
    assert found["forecasts"]["target"] == "2026-12-26"


def test_history_without_an_archive_outlives_the_intraday_window():
    seal_day(NIGHT)
    night = next_night()
    for code in ("usdt", "gram"):
        points = dr.saved(f"v1/intraday/{code}")["points"]
        write(f"v1/intraday/{code}", {"points": [p for p in points if dr.local(p["ts"]).date() != MONDAY]})
    seal_day(night, Hub(kept()))
    replayed = dr.replay([body(WEDNESDAY), body(THURSDAY)])
    for code in ("usdt", "gram"):
        assert MONDAY.isoformat() in replayed[code]
        assert None not in body(THURSDAY)["history"][code].values()


def test_the_forecasts_name_their_method():
    seal_day(NIGHT)
    assert body(WEDNESDAY)["forecasts"]["method"] == dr.fc.METHODS[dr.fc.DEFAULT_METHOD]


def test_a_record_with_a_later_field_still_opens():
    seal_day(NIGHT)
    later = {**body(WEDNESDAY), "extra": 1}
    assert dr.opened(dr.sealed(later, KEYS), KEYS) == later


def test_the_forecast_inputs_are_rebuilt_from_the_records_alone():
    seal_day(NIGHT)
    seal_day(next_night(), Hub(kept()))
    records = [body(WEDNESDAY), body(THURSDAY)]
    for path in dr.DIST.rglob("*"):
        if path.is_file():
            path.unlink()
    assert dr.ranges(dr.replay(records[:1])) == records[0]["forecasts"]["codes"]
    assert dr.ranges(dr.replay(records)) == records[1]["forecasts"]["codes"]


def test_a_removed_history_day_stays_removed_on_replay():
    first = {"day": "1", "history": {"usd": {"a": 1, "b": 2}}}
    second = {"day": "2", "history": {"usd": dr.changed({"a": 1, "b": 2}, {"b": 3})}}
    assert dr.replay([second, first]) == {"usd": {"b": 3}}


def test_later_points_and_headlines_cannot_change_an_earlier_record():
    seal_day(NIGHT)
    before = body(WEDNESDAY)
    first = kept()
    headline(THURSDAY, 0, "later")
    for code in dr.CODES:
        doc = dr.saved(f"v1/intraday/{code}")
        write(f"v1/intraday/{code}", {"points": [*doc["points"], point(THURSDAY, 0, 1)]})
    again = seal_day(NIGHT, Hub(first))
    assert kept() == first and "sealed already" in again[-1]
    for path in dr.OUT.glob("*.bin"):
        path.unlink()
    seal_day(NIGHT)
    assert body(WEDNESDAY) == before


@pytest.mark.parametrize("archive, what", [
    ({"2026-12-22.bin": b"damaged"}, "unreadable 2026-12-22"), (b"not a zip", "download 0 BadZipFile"),
    (requests.ConnectionError(), "download 0 ConnectionError")])
def test_a_broken_earlier_file_is_reported_and_today_is_still_sealed(archive, what):
    lines = seal_day(NIGHT, Hub(archive))
    found = body(WEDNESDAY)
    assert lines[0].startswith("::warning::") and found["problems"][0].startswith(what)


def test_missing_earlier_days_are_counted_and_today_is_still_sealed():
    lines = seal_day(next_night())
    assert body(THURSDAY)["missedDays"] == ["2026-12-23"]
    assert lines[0] == "::warning::day record: earlier files with problems 0, missed days 1"


def test_only_a_readable_copy_of_a_day_counts():
    seal_day(NIGHT)
    good = kept()["2026-12-23.bin"]
    other = dr.sealed({**body(WEDNESDAY), "made": tehran(THURSDAY, 2).isoformat()}, KEYS)
    archives = ({"2026-12-23.bin": b"damaged"}, {"2026-12-23.bin": good}, {"2026-12-23.bin": other, "x.txt": b""},
                None)
    files, records, problems = dr.stored_days(Hub(*archives), KEYS)
    assert files == {"2026-12-23": good} and records[0]["made"] == NIGHT.isoformat() and len(problems) == 1
    assert dr.stored_days(Hub({"2026-12-23.bin": good}, owner=2), KEYS) == ({}, [], [])


def test_a_record_of_another_shape_is_rejected():
    with pytest.raises(ValueError):
        dr.opened(dr.sealed({"day": "x"}, KEYS), KEYS)


def test_unavailable_headlines_and_hourly_points_are_problems_not_failures():
    headline_log.log_path(dr.STATE).unlink()

    def down(_):
        raise requests.ConnectionError

    with pytest.raises(dr.NotReady, match="hourly"):
        dr.record(ENV, print, NIGHT, Hub(), down)
    assert not dr.OUT.exists()
    seal_day(LAST_TRY, fetch=down)
    assert body(WEDNESDAY)["problems"] == ["hourly ConnectionError", "headlines FileNotFoundError"]


def test_without_saved_history_nothing_is_sealed():
    (dr.DIST / "v1/daily.json").unlink()
    with pytest.raises(dr.NotReady, match="no saved history"):
        dr.record(ENV, print, NIGHT, Hub(), rows)
    assert not dr.OUT.exists()


def test_a_day_whose_evening_never_published_is_sealed_with_the_gap_named():
    for code in dr.CODES:
        write(f"v1/intraday/{code}", {"points": [point(WEDNESDAY, hour, 1) for hour in (10, 17)]})
    seal_day(NIGHT)
    assert "saved points stop at 17:00" in body(WEDNESDAY)["problems"]


def test_a_day_with_no_points_is_left_for_a_later_run():
    for code in dr.CODES:
        write(f"v1/intraday/{code}", {"points": [point(MONDAY, 10, 1)]})
    with pytest.raises(dr.NotReady, match="no saved points"):
        dr.record(ENV, print, NIGHT, Hub(), rows)
    assert not dr.OUT.exists()


def test_sealing_needs_the_state_key():
    with pytest.raises(dr.NotReady, match="state key"):
        dr.record({"GHEYMAT_PAYLOAD_KEY": ENV["GHEYMAT_STATE_KEY"]}, print, NIGHT, Hub(), rows)


class Http:
    def get(self, url, **kwargs):
        self.seen = url, kwargs["headers"]["Authorization"]
        return requests.models.Response() if url.endswith("fail") else Reply200()


class Reply200:
    def raise_for_status(self):
        pass


def test_the_api_client_uses_the_repository_and_token():
    http = Http()
    hub = dr.GitHub({"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t"}, http)
    hub.get("/x")
    assert http.seen == ("https://api.github.com/repos/o/r/x", "Bearer t")
    hub.get("https://elsewhere")
    assert http.seen[0] == "https://elsewhere"


@pytest.mark.parametrize("error, line", [
    (dr.NotReady("why"), "::error::day record: not sealed, why"),
    (KeyError("secret"), "::error::day record: failed (KeyError)")])
def test_a_failure_is_logged_without_its_details(monkeypatch, error, line):
    def fail(*_):
        raise error

    lines = []
    monkeypatch.setattr(dr, "record", fail)
    assert dr.main({"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t"}, lines.append) == 1
    assert lines == [line]


def test_the_job_is_started_by_hand_and_writes_nothing_shared():
    text = (Path(__file__).resolve().parent.parent / ".github/workflows/report.yml").read_text()
    job = text.split("\n  day-record:\n")[1].split("\n  news-read:\n")[0]
    assert "cache/save" not in job and "write" not in job and "actions/cache/restore@" in job
    assert "GHEYMAT_SIGNING_KEY" not in job and "TELEGRAM" not in job and "CLOUDFLARE" not in job
    assert "retention-days: 90" in job and "name: day-record\n" in job


def test_hourly_points_after_the_day_are_left_out():
    seal_day(NIGHT, fetch=every({"ts": stamp(MONDAY, 3), "sp": 1}, {"ts": stamp(WEDNESDAY, 23, 59), "sp": 2},
                                {"ts": stamp(THURSDAY, 0), "sp": 3}))
    assert [p[1] for p in body(WEDNESDAY)["hourly"]] == [1, 2]
    assert body(WEDNESDAY)["hourlyAfter"] == [[stamp(THURSDAY, 0), 3, None]]


def test_a_forecast_generated_after_the_day_is_a_problem():
    write("v1/ai/forecast/usd", forecast_doc(stamp(THURSDAY, 0)))
    seal_day(NIGHT)
    assert body(WEDNESDAY)["problems"] == ["forecast after day usd"]


def test_a_next_morning_point_does_not_hide_a_failed_evening():
    for code in dr.CODES:
        write(f"v1/intraday/{code}", {"points": [point(WEDNESDAY, 17, 1), point(THURSDAY, 9, 1)]})
    seal_day(tehran(THURSDAY, 10))
    assert body(WEDNESDAY)["problems"][0] == "saved points stop at 17:00"


def test_a_code_that_stops_early_is_a_problem():
    doc = dr.saved("v1/intraday/emami")
    write("v1/intraday/emami", {"points": [p for p in doc["points"] if dr.local(p["ts"]).hour < 20]})
    seal_day(NIGHT)
    assert body(WEDNESDAY)["problems"] == ["points stop early emami", "close before the evening emami"]


@pytest.mark.parametrize("damage", [Path.unlink, lambda p: p.write_text("{", encoding="utf-8")])
def test_a_missing_or_unreadable_document_is_a_problem(damage):
    damage(dr.DIST / "v1/intraday/usd")
    seal_day(NIGHT)
    assert body(WEDNESDAY)["problems"] == ["intraday missing usd"]


def test_a_forecast_that_stops_being_published_is_a_problem():
    seal_day(NIGHT)
    night = next_night()
    (dr.DIST / "v1/ai/forecast/gram").unlink()
    seal_day(night, Hub(kept()), fetch=every({"ts": stamp(THURSDAY, 3), "sp": 1}))
    assert body(THURSDAY)["problems"] == ["forecast missing gram"] and body(THURSDAY)["notes"] == []


def test_a_normal_night_has_no_problems():
    for code in dr.METALS:
        points = dr.saved(f"v1/intraday/{code}")["points"]
        evening = [p for p in points if dr.local(p["ts"]).hour != 23]
        write(f"v1/intraday/{code}", {"points": [*evening, point(WEDNESDAY, 20, 5, 31)]})
    for code in ("usdt", "gram"):
        (dr.DIST / f"v1/ai/forecast/{code}").unlink()
    seal_day(NIGHT)
    assert body(WEDNESDAY)["closes"]["emami"]["ts"] == stamp(WEDNESDAY, 20, 31)
    assert body(WEDNESDAY)["problems"] == []
    assert body(WEDNESDAY)["notes"] == ["forecast missing usdt", "forecast missing gram"]


def test_the_hourly_points_of_every_code_are_kept():
    seal_day(NIGHT, fetch=every({"ts": stamp(THURSDAY, 0), "sp": 7}, {"ts": stamp(WEDNESDAY, 23), "bp": 6},
                                {"ts": stamp(WEDNESDAY, 23), "sp": 8}))
    assert body(WEDNESDAY)["hourlyAll"] == dict.fromkeys(dr.CODES, [
        [stamp(WEDNESDAY, 23), None, 6], [stamp(WEDNESDAY, 23), 8, None], [stamp(THURSDAY, 0), 7, None]])


@pytest.mark.parametrize("missing", [dr.CODES, ("usdt",), ("emami",)])
def test_a_missing_hourly_row_is_a_problem(missing):
    def partly(_):
        return [r for r in rows(_) if r == "odd" or r["ab"] not in missing]

    with pytest.raises(dr.NotReady, match="hourly"):
        dr.record(ENV, print, LAST_TRY - timedelta(minutes=1), Hub(), partly)
    assert not dr.OUT.exists()
    seal_day(LAST_TRY, fetch=partly)
    assert body(WEDNESDAY)["problems"] == ["hourly missing"]


def test_a_later_run_the_same_night_seals_the_hourly_points_an_earlier_one_missed():
    with pytest.raises(dr.NotReady, match="hourly"):
        dr.record(ENV, print, NIGHT, Hub(), lambda _: [])
    seal_day(tehran(THURSDAY, 3, 30))
    assert set(body(WEDNESDAY)["hourlyAll"]) == set(dr.CODES) and body(WEDNESDAY)["problems"] == []


def test_the_copy_made_first_wins_over_a_later_second_seal():
    seal_day(NIGHT)
    first = kept()["2026-12-23.bin"]
    second = dr.sealed({**body(WEDNESDAY), "made": tehran(THURSDAY, 2).isoformat()}, KEYS)
    files, records, _ = dr.stored_days(Hub({"2026-12-23.bin": second}, {"2026-12-23.bin": first}), KEYS)
    assert files == {"2026-12-23": first} and records[0]["made"] == NIGHT.isoformat()


def test_an_evening_point_after_the_close_does_not_hide_an_afternoon_close():
    write("v1/intraday/emami", {"points": [point(WEDNESDAY, hour, 5) for hour in (10, 17, 23)]})
    seal_day(NIGHT)
    assert body(WEDNESDAY)["problems"] == ["close before the evening emami"]


def test_hourly_points_from_older_days_do_not_hide_a_missing_day():
    seal_day(LAST_TRY, fetch=every({"ts": stamp(MONDAY, 3), "sp": 1}))
    assert body(WEDNESDAY)["problems"] == ["hourly missing"]


def test_a_missing_dollar_forecast_is_a_problem_from_the_first_record():
    (dr.DIST / "v1/ai/forecast/usd").unlink()
    seal_day(NIGHT)
    assert body(WEDNESDAY)["problems"] == ["forecast missing usd"] and body(WEDNESDAY)["notes"] == []
