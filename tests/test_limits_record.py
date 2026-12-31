import base64
import io
import json
import math
import os
import zipfile
from datetime import date, datetime, timedelta

import pytest

import day_record as dr
import headline_log

ENV = {"GHEYMAT_STATE_KEY": base64.b64encode(b"s" * 32).decode()}
KEYS = headline_log.state_keys(ENV, dr.INFO)
DAY_ONE, DAY_TWO, DAY_THREE = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY", raising=False)
    monkeypatch.setattr(dr, "pause", lambda _: None)


def tehran(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=dr.TEHRAN)


def stamp(day, hour, minute=0):
    return tehran(day, hour, minute).astimezone(dr.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def point(day, hour, price=1, minute=0):
    return {"ts": stamp(day, hour, minute), "sell": price}


def test_missed_days_count_from_the_first_record():
    assert dr.missed({"2026-12-24": b""}, date(2026, 12, 26)) == ["2026-12-23", "2026-12-25"]


def test_the_next_opening_is_at_eight_and_skips_friday():
    assert dr.next_opening(date(2026, 12, 23)) == tehran(date(2026, 12, 24), 8)
    assert dr.next_opening(date(2026, 12, 24)) == tehran(date(2026, 12, 26), 8)


def test_day_points_keep_only_that_day():
    doc = {"points": [point(DAY_ONE, 23), point(DAY_TWO, 0), point(DAY_THREE, 0)]}
    assert dr.day_points(doc, DAY_TWO) == [point(DAY_TWO, 0)]


@pytest.mark.parametrize(("code", "minute", "price"), [("emami", 45, 7.0), ("emami", 46, 5.0), ("usd", 46, 7.0)])
def test_only_a_metal_close_stops_in_the_evening(code, minute, price):
    doc = {"points": [point(DAY_ONE, 20, 7, minute), point(DAY_ONE, 10, 5)]}
    assert dr.own_closes(doc, code, DAY_ONE)[DAY_ONE][0] == price


def test_a_close_needs_a_price_and_a_day_in_range():
    doc = {"points": [point(DAY_ONE, 10, 0), point(DAY_TWO, 10, 5), point(DAY_THREE, 10, 6)]}
    assert dr.own_closes(doc, "usd", DAY_TWO) == {DAY_TWO: (5.0, stamp(DAY_TWO, 10))}


def test_own_points_only_extend_the_saved_history():
    daily = {"codes": {"usd": {"2026-06-02": [None, 2], "2026-06-01": [None, 1], "2026-06-04": [None, 9]}}}
    doc = {"points": [point(DAY_TWO, 10, 70), point(DAY_THREE, 10, 30)]}
    assert dr.used_history("usd", daily, doc, DAY_TWO) == {"2026-06-01": 1.0, "2026-06-02": 2.0}
    assert dr.used_history("usd", daily, doc, DAY_THREE) == {"2026-06-01": 1.0, "2026-06-02": 2.0, "2026-06-03": 30.0}


def test_a_day_is_open_when_a_coin_moves_outside_friday():
    days = [date(2026, 6, d) for d in (1, 2, 3, 5, 6)]
    closes = {"emami": dict(zip(days, (1, 1, 2, 3, 3))), "azadi": {days[0]: 4}, "usd": {days[1]: 9}}
    assert dr.open_days(closes) == [days[0], days[2]]


def test_a_change_of_unit_is_taken_out():
    points, breaks = dr.same_unit([(DAY_ONE, 100.0), (DAY_TWO, 100000.0), (DAY_THREE, 100500.0)])
    assert [p for _, p in points] == pytest.approx([100.0, 100.0, 100.5]) and breaks == {DAY_TWO}


@pytest.mark.parametrize(("price", "broken"), [(200.0, False), (250.0, True), (40.0, True)])
def test_only_more_than_a_doubling_is_a_change_of_unit(price, broken):
    assert bool(dr.same_unit([(DAY_ONE, 100.0), (DAY_TWO, price)])[1]) is broken


def test_next_day_returns_join_only_neighbouring_open_days():
    days = [date(2026, 6, d) for d in (1, 2, 3, 4, 6, 7)]
    series = dr.fc.Series(list(zip([*days[:2], *days[3:]], (10.0, 11.0, 13.0, 14.0, 17.0))))
    a, _, c, d, e = series.dates
    assert dr.next_day_returns(series, days, {e}) == [
        (a, days[1], math.log(1.1), series.sigma[0]), (c, d, math.log(14 / 13), series.sigma[2])]


def test_the_window_holds_three_years_up_to_the_day():
    day = date(2026, 6, 1)
    first = day - timedelta(days=dr.fc.LOOKBACK_DAYS)
    one = timedelta(days=1)
    returns = [(first - one, first, 0.0, 1.0), (first, first + one, 0.0, 1.0), (day - one, day, 0.0, 1.0),
               (day, day + one, 0.0, 1.0)]
    assert dr.window_of(returns, day) == returns[1:3]


class Flat:
    def sigma_at(self, _):
        return 4.0


def window(*moves):
    return [(DAY_ONE, DAY_ONE, move, 2.0) for move in moves]


def test_the_three_ranges_of_a_window(monkeypatch):
    monkeypatch.setattr(dr.fc, "band_at", lambda *_: (-1.0, 0.0, 3.0))
    bands = dr.bands_at(Flat(), window(0.1, -0.2, 0.3, -0.4, 0.5, 0.0), DAY_ONE)
    edge = dr.fc.quantile([0.0, 0.1, 0.2, 0.3, 0.4, 0.5], dr.fc.BAND)
    assert bands["follows"] == [-1.0, 3.0] and bands["fixed"] == [-edge, edge]
    assert bands["even"] == pytest.approx([-2 * edge, 2 * edge])


@pytest.mark.parametrize(("moves", "follows"), [
    ((0.0, 0.0, 1, 1, 1, 1, 1, 1, 1, 1), None), ((0.0, 0.0, 1, 1, 1), None), ((1, 1, 1, 1, 1), None),
])
def test_a_range_needs_enough_moving_days_and_a_band(monkeypatch, moves, follows):
    monkeypatch.setattr(dr.fc, "band_at", lambda *_: (-1, 0, 1) if 0.0 in moves else follows)
    assert dr.bands_at(Flat(), window(*moves), DAY_ONE) is None


def test_one_still_day_in_ten_keeps_the_range(monkeypatch):
    monkeypatch.setattr(dr.fc, "band_at", lambda *_: (-1, 0, 1))
    assert dr.bands_at(Flat(), window(0.0, 1, 1, 1, 1, 1, 1, 1, 1, 1), DAY_ONE) is not None


def history_of(*prices):
    return {f"2026-06-0{n}": price for n, price in enumerate(prices, 1)}


def test_ranges_are_made_for_codes_that_reach_the_last_open_day(monkeypatch):
    asked = []
    monkeypatch.setattr(dr, "bands_at", lambda s, r, day: asked.append(day) or (None if s.prices[0] == 8 else "b"))
    monkeypatch.setattr(dr.fc.Series, "regime_of", lambda _, day: day.isoformat())
    found = dr.ranges({"emami": history_of(1, 2, 3, 4, 5), "azadi": history_of(1, 2, 5, 5, 5),
                       "gram": {}, "half": history_of(8, 8, 8, 8, 9), "usd": history_of(1, 2, 3)})
    last = "2026-06-04"
    assert sorted(found) == ["azadi", "emami"] and set(asked) == {date(2026, 6, 4)}
    assert found["emami"] == {"basisDay": last, "basis": 4, "bands": "b", "state": last, "still": False}


def test_a_price_is_still_after_three_equal_closes(monkeypatch):
    monkeypatch.setattr(dr, "bands_at", lambda *_: "b")
    found = dr.ranges({"emami": history_of(1, 2, 3, 4, 5, 6), "azadi": history_of(1, 2, 4, 4, 4, 4),
                       "half": history_of(1, 2, 3, 3, 4, 4)})
    assert [found[c]["still"] for c in ("azadi", "emami", "half")] == [True, False, False]


def test_replay_applies_days_in_order_and_drops_removed_prices():
    records = [{"day": "2", "history": {"usd": {"a": None, "c": 3}}}, {"day": "1", "history": {"usd": {"a": 1, "b": 2}}}]
    assert dr.replay(records) == {"usd": {"b": 2, "c": 3}}


def test_changed_lists_only_the_differences():
    assert dr.changed({"a": 1, "b": 2, "c": 3}, {"b": 2, "c": 4, "d": 5}) == {"a": None, "c": 4, "d": 5}


def made(day, target, **codes):
    return {"day": day, "forecasts": {"target": target, "codes": {c: {"basis": b} for c, b in codes.items()}}}


def test_the_outcome_judges_the_latest_earlier_record():
    records = [made("2026-06-01", "2026-06-03", usd=1), made("2026-06-02", "2026-06-03", usd=100, emami=1),
               made("2026-06-03", "2026-06-03", usd=7)]
    history = {"usd": {"2026-06-03": 110}}
    assert dr.outcome(records, DAY_THREE, history) == {
        "of": "2026-06-02", "codes": {"usd": {"close": 110, "moved": math.log(1.1)}}}
    assert dr.outcome(records, DAY_ONE, history) is None


def test_the_outcome_waits_for_its_own_target_day():
    records = [made("2026-06-01", "2026-06-02", usd=1)]
    assert dr.outcome(records, DAY_THREE, {"usd": {"2026-06-03": 2}}) == {"of": "2026-06-01", "codes": {}}


def test_a_saved_document_is_read_from_the_build_folder():
    (dr.DIST / "v1").mkdir(parents=True)
    (dr.DIST / "v1/x.json").write_text('{"a": 1}', encoding="utf-8")
    assert dr.saved("v1/x.json") == {"a": 1}


def saved_docs(monkeypatch, **changes):
    docs = {f"v1/intraday/{code}": {"points": [point(DAY_ONE, 20 if code in dr.METALS else 23)]} for code in dr.CODES}
    docs["v1/daily.json"] = {"codes": {"usd": {}}}
    docs.update({f"v1/intraday/{code}": doc for code, doc in changes.items()})
    monkeypatch.setattr(dr, "saved", docs.get)
    return docs


def test_points_up_to_the_exact_closing_times_are_complete(monkeypatch):
    saved_docs(monkeypatch)
    problems = []
    daily, docs = dr.saved_inputs(DAY_ONE, problems)
    assert problems == [] and daily == {"codes": {"usd": {}}} and set(docs) == set(dr.CODES)


def test_points_one_minute_short_are_named(monkeypatch):
    short = {code: {"points": [point(DAY_ONE, 19 if code in dr.METALS else 22, 1, 59)]} for code in dr.CODES}
    saved_docs(monkeypatch, **short)
    problems = []
    dr.saved_inputs(DAY_ONE, problems)
    assert problems == ["saved points stop at 22:59", *(f"points stop early {code}" for code in dr.CODES)]


def test_a_missing_document_is_named(monkeypatch):
    saved_docs(monkeypatch, usd=None)
    problems = []
    assert dr.saved_inputs(DAY_ONE, problems)[1]["usd"] == {}
    assert problems == ["intraday missing usd"]


@pytest.mark.parametrize("daily", [None, {"codes": {}}])
def test_no_history_means_not_ready(monkeypatch, daily):
    saved_docs(monkeypatch)["v1/daily.json"] = daily
    with pytest.raises(dr.NotReady, match="no saved history"):
        dr.saved_inputs(DAY_ONE, [])


def forecast(day):
    return {"generatedAt": stamp(day, 12), "low": 1, "extra": 2}


def test_forecasts_are_copied_and_late_or_missing_ones_named(monkeypatch):
    docs = {"v1/ai/forecast/emami": forecast(DAY_TWO), "v1/ai/forecast/half": forecast(DAY_THREE)}
    monkeypatch.setattr(dr, "saved", docs.get)
    problems, notes = [], []
    found = dr.published_forecasts(DAY_TWO, [{"published": {"azadi": {}}}, {}], problems, notes)
    assert sorted(found) == ["emami", "half"]
    assert found["emami"] == {**dict.fromkeys(dr.PUBLISHED_FIELDS), "generatedAt": stamp(DAY_TWO, 12), "low": 1}
    assert problems == ["forecast missing usd", "forecast missing azadi", "forecast after day half"]
    assert notes == [f"forecast missing {c}" for c in ("usdt", "quarter", "gerami", "gram")]


def test_only_the_headlines_of_the_day_are_kept(monkeypatch):
    dr.STATE.mkdir()
    headline_log.log_path(dr.STATE).write_bytes(b"")
    rows = [{"id": n, "first_seen": stamp(day, 12), "title": "t"} for n, day in enumerate((DAY_ONE, DAY_TWO, DAY_THREE))]
    monkeypatch.setattr(dr.headline_log, "read_rows", lambda *_: rows)
    problems = []
    assert dr.headlines(ENV, DAY_TWO, problems) == [
        {"id": 1, "first_seen": stamp(DAY_TWO, 12), "category": None, "model_effect": None, "model_confidence": None}]
    assert problems == []


def test_an_absent_headline_log_is_a_problem():
    problems = []
    assert dr.headlines(ENV, DAY_ONE, problems) == []
    assert problems == ["headlines FileNotFoundError"]


def hourly(*points):
    return ["odd", {"ab": "eur"}, *({"ab": code, "ps": list(points)} for code in dr.CODES)]


def test_hourly_points_are_kept_in_time_order():
    early, late = {"ts": stamp(DAY_ONE, 1), "sp": 9, "bp": 8}, {"ts": stamp(DAY_ONE, 2), "sp": 3}
    problems = []
    found = dr.hourly_points(lambda _: hourly(late, early, {"ts": None}), DAY_ONE, problems)
    assert found["usd"] == [[stamp(DAY_ONE, 1), 9, 8], [stamp(DAY_ONE, 2), 3, None]]
    assert sorted(found) == sorted(dr.CODES) and problems == []


@pytest.mark.parametrize("rows", [hourly({"ts": stamp(DAY_TWO, 1)}), [{"ab": "usd", "ps": None}]])
def test_hourly_points_of_another_day_do_not_count(rows):
    problems = []
    assert dr.hourly_points(lambda _: rows, DAY_ONE, problems)
    assert problems == ["hourly missing"]


def test_a_failed_hourly_fetch_is_a_problem():
    problems = []
    assert dr.hourly_points(lambda _: 1 / 0, DAY_ONE, problems) == {}
    assert problems == ["hourly ZeroDivisionError"]


def built(monkeypatch, now, records=(), evening=20):
    docs = {code: {"points": [point(DAY_TWO, evening, 5)]} for code in dr.CODES}
    daily = {"codes": {code: {"2026-06-01": [None, 4]} for code in dr.CODES if code != "gram"}}
    tether = [[stamp(day, 1), 1, 1] for day in (DAY_ONE, DAY_TWO, DAY_THREE)]
    monkeypatch.setattr(dr, "saved_inputs", lambda *_: (daily, docs))
    monkeypatch.setattr(dr, "hourly_points", lambda *_: {dr.TETHER: tether})
    monkeypatch.setattr(dr, "headlines", lambda *_: [])
    monkeypatch.setattr(dr, "ranges", lambda _: {})
    monkeypatch.setattr(dr, "published_forecasts", lambda *_: {})
    problems = []
    return dr.build(ENV, DAY_TWO, now, None, list(records), problems), problems


def test_the_record_splits_the_day_from_what_followed(monkeypatch):
    found, problems = built(monkeypatch, tehran(DAY_THREE, 1))
    assert found["hourly"] == [[stamp(DAY_ONE, 1), 1, 1], [stamp(DAY_TWO, 1), 1, 1]]
    assert found["hourlyAfter"] == [[stamp(DAY_THREE, 1), 1, 1]]
    assert found["closes"]["usd"] == {"price": 5.0, "ts": stamp(DAY_TWO, 20)}
    assert found["noHistory"] == ["gram"] and found["day"] == "2026-06-02" and problems == []


def test_history_of_the_same_or_a_later_day_is_not_known_yet(monkeypatch):
    def earlier(day, price):
        return {"day": day, "forecasts": {"target": "", "codes": {}},
                "history": {"gram": {day: price}, "usd": {"2026-06-01": price}}}

    records = [earlier("2026-05-30", 4), earlier("2026-06-02", 9)]
    found, _ = built(monkeypatch, tehran(DAY_THREE, 1), records)
    assert found["history"]["gram"] == {"2026-06-02": 5.0}
    assert found["history"]["usd"] == {"2026-06-02": 5.0}


@pytest.mark.parametrize(("minute", "late"), [(59, False), (60, True), (61, True)])
def test_a_record_is_late_from_the_opening(monkeypatch, minute, late):
    now = tehran(DAY_THREE, 7) + timedelta(minutes=minute)
    assert built(monkeypatch, now)[0]["forecasts"]["late"] is late


def test_a_metal_close_before_the_evening_is_named(monkeypatch):
    _, problems = built(monkeypatch, tehran(DAY_THREE, 1), evening=19)
    assert problems == [f"close before the evening {code}" for code in dr.METALS]


def test_a_metal_without_a_close_is_named(monkeypatch):
    _, problems = built(monkeypatch, tehran(DAY_THREE, 1), evening=21)
    assert problems == [f"close before the evening {code}" for code in dr.METALS]


def test_a_record_opens_with_exactly_the_required_fields():
    body = dict.fromkeys(dr.REQUIRED, 1)
    assert dr.opened(dr.sealed(body, KEYS), KEYS) == body
    with pytest.raises(ValueError, match="record shape"):
        dr.opened(dr.sealed({"day": 1}, KEYS), KEYS)


def zipped(files):
    found = io.BytesIO()
    with zipfile.ZipFile(found, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    return found.getvalue()


class Reply:
    def __init__(self, content=b"", listing=None):
        self.content, self.listing = content, listing

    def json(self):
        return self.listing

    def raise_for_status(self):
        pass


class Hub:
    def __init__(self, *archives, expired=(), foreign=()):
        self.archives, self.expired, self.foreign, self.asked = archives, expired, foreign, []

    def get(self, path, **params):
        if path != "/actions/artifacts":
            return Reply(zipped(self.archives[int(path)]))
        self.asked.append(params)
        items = [{"id": i, "expired": i in self.expired, "created_at": str(i), "archive_download_url": str(i),
                  "workflow_run": {"head_repository_id": 2 if i in self.foreign else 1, "repository_id": 1}}
                 for i in range(len(self.archives))]
        return Reply(listing={"artifacts": items[::-1]})


def copy_of(hour, mark=0):
    return dr.sealed({**dict.fromkeys(dr.REQUIRED, mark), "made": tehran(DAY_TWO, hour).isoformat()}, KEYS)


def test_stored_days_prefer_the_copy_made_first():
    first, again, later, sooner = copy_of(3), copy_of(3, 1), copy_of(4), copy_of(2)
    hub = Hub({"2026-06-01.bin": first}, {"2026-06-01.bin": again, "2026-06-02.bin": later},
              {"2026-06-02.bin": sooner, "x": b""})
    files, records, problems = dr.stored_days(hub, KEYS)
    assert files == {"2026-06-01": first, "2026-06-02": sooner} and problems == []
    assert [r["day"] for r in records] == [0, 0]
    assert hub.asked == [{"name": "day-record", "per_page": 100}]


def test_only_the_newest_three_readable_downloads_are_used():
    copies = [{f"2026-06-0{n}.bin": copy_of(n)} for n in range(1, 6)]
    assert sorted(dr.stored_days(Hub(*copies), KEYS)[0]) == ["2026-06-03", "2026-06-04", "2026-06-05"]


def test_older_copies_are_read_while_a_day_is_missing():
    full = {f"2026-12-{day}.bin": copy_of(1) for day in (23, 24, 25)}
    short = {"2026-12-26.bin": copy_of(2)}
    files, _, problems = dr.stored_days(Hub(full, short, short, short), KEYS)
    assert sorted(files) == ["2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26"] and problems == []


def test_a_failed_download_is_replaced_by_an_older_copy(monkeypatch):
    real = dr.downloaded

    def broken(hub, url):
        if url == "4":
            raise ValueError
        return real(hub, url)

    monkeypatch.setattr(dr, "downloaded", broken)
    copies = [{f"2026-06-0{n}.bin": copy_of(n)} for n in range(1, 6)]
    files, _, problems = dr.stored_days(Hub(*copies), KEYS)
    assert sorted(files) == ["2026-06-02", "2026-06-03", "2026-06-04"] and problems == ["download 4 ValueError"]


def test_expired_and_foreign_files_are_ignored():
    hub = Hub({"2026-06-01.bin": copy_of(1)}, {"2026-06-02.bin": copy_of(1)}, expired=(0,), foreign=(1,))
    assert dr.stored_days(hub, KEYS) == ({}, [], [])


def test_an_unreadable_copy_is_kept_and_reported():
    files, records, problems = dr.stored_days(Hub({"2026-06-01.bin": b"bad"}), KEYS)
    assert files == {"2026-06-01": b"bad"} and records == [] and problems[0].startswith("unreadable 2026-06-01 ")


class Failing:
    def __init__(self):
        self.calls = 0

    def get(self, _):
        self.calls += 1
        return Reply(b"not a zip")


def test_a_download_is_tried_three_times_with_five_seconds_between(monkeypatch):
    waits = []
    monkeypatch.setattr(dr, "pause", waits.append)
    hub = Failing()
    with pytest.raises(zipfile.BadZipFile):
        dr.downloaded(hub, "u")
    assert hub.calls == 3 and waits == [5, 5]


class Http:
    def get(self, url, **kwargs):
        self.seen = url, kwargs["timeout"]
        self.reply = Reply()
        return self.reply


def test_the_api_call_has_fixed_timeouts():
    http = Http()
    hub = dr.GitHub({"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t"}, http)
    assert hub.get("/x") is http.reply
    assert http.seen == (f"{dr.API}o/r/x", (5, 30))


def test_records_are_written_into_a_new_or_existing_folder(tmp_path):
    for _ in range(2):
        dr.keep({"2026-06-01": b"a"}, tmp_path / "a" / "b")
    assert (tmp_path / "a" / "b" / "2026-06-01.bin").read_bytes() == b"a"


def body_of(problems=()):
    return {"day": "d", "made": "m", "history": {"usd": [1, 2]}, "forecasts": {"codes": {"a": 1}, "late": False},
            "points": {"usd": [1, 2], "eur": [3]}, "closes": {"a": 1}, "hourly": [1], "headlines": [],
            "published": {}, "noHistory": [], "missedDays": [], "problems": list(problems), "notes": ["n"]}


def test_the_summary_counts_each_part():
    assert dr.summary(body_of()) == (
        "points 3, closes 1, hourly 1, headlines 0, history days 2, forecast codes 1, published forecasts 0, "
        "codes without history 0, missed days 0, problems 0, notes 1")


def run(monkeypatch, now, found=((), (), ()), problems=()):
    lines = []
    files, records, earlier = found
    monkeypatch.setattr(dr, "stored_days", lambda *_: (dict(files), list(records), list(earlier)))
    monkeypatch.setattr(dr, "build", lambda *_: body_of(problems))
    assert dr.record(ENV, lines.append, now, None, None) == 0
    return lines


def test_the_record_is_named_for_the_day_before(monkeypatch):
    lines = run(monkeypatch, tehran(date(2026, 12, 24), 1))
    assert [p.name for p in dr.OUT.iterdir()] == ["2026-12-23.bin"]
    assert lines[0].startswith("day record: 2026-12-23 read back, points 3")


@pytest.mark.parametrize(("files", "earlier"), [({"2026-12-23": b""}, ["x"]), ({}, [])])
def test_earlier_problems_or_gaps_alone_are_warned(monkeypatch, files, earlier):
    now = tehran(date(2026, 12, 25 if not files else 24), 1)
    assert run(monkeypatch, now, (files, (), earlier))[0].startswith("::warning::")


def test_a_sealed_day_is_not_sealed_again(monkeypatch):
    lines = run(monkeypatch, tehran(date(2026, 12, 24), 1), ({"2026-12-23": b""}, (), ()))
    assert lines == ["day record: 2026-12-23 is sealed already, earlier files 1"] and not dr.OUT.exists()


def test_missing_hourly_prices_wait_until_five(monkeypatch):
    with pytest.raises(dr.NotReady, match="hourly"):
        run(monkeypatch, tehran(date(2026, 12, 24), 4, 59), problems=["hourly missing"])
    assert run(monkeypatch, tehran(date(2026, 12, 24), 5), problems=["hourly missing"])


def test_other_problems_do_not_wait(monkeypatch):
    assert run(monkeypatch, tehran(date(2026, 12, 24), 1), problems=["notes"])


def test_no_key_is_not_ready():
    with pytest.raises(dr.NotReady, match="state key"):
        dr.record({}, [].append, tehran(DAY_TWO, 1), None, None)


@pytest.mark.parametrize("given", [None, {"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t"}])
def test_main_passes_on_the_environment_and_the_result(monkeypatch, given):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GH_TOKEN", "t")
    seen = []
    monkeypatch.setattr(dr, "record", lambda env, *_: seen.append(env) or 0)
    assert dr.main(given, [].append) == 0
    assert seen[0] is (os.environ if given is None else given)


def test_a_failed_run_answers_one(monkeypatch):
    monkeypatch.setattr(dr, "record", lambda *_: json.loads("{"))
    assert dr.main({"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t"}, [].append) == 1
