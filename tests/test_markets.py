import json
import sys
import threading
import time
from datetime import date

import pytest

import gheymat_markets as mk
import verify_sealed

NOW = 1798040000.0
STAMP = '<div class="group-refreshdate-wrapper">دوشنبه ۳۰ آذر ۱۴۰۵ ساعت ۱۶:۱۰:۳۲</div>'
DAY = "2026-12-21"
SCALE = {"XAG": 1, "XPT": 30, "XPD": 20, "HG": 0.1}


def page(prices, count=110, stamp=STAMP, second=None):
    rows = "".join(
        f'<tr><td class="entryrtl"><a href="x">{"دنا پلاس MT6" if n == 0 else f"خودرو {n}"}</a></td><td><span>{prices.get(n, "۳,۲۹۰,۰۰۰,۰۰۰")}</span></td>'
        f'<td><span>{(second or {}).get(n, "۳,۰۱۵,۰۰۰,۰۰۰")}</span></td><td><a href="?iid={n + 1}">c</a></td></tr>' for n in range(count))
    return f'{stamp}<table><tr class="catsection"><td>ایران خودرو</td></tr>{rows}</table>'


class Reply:
    status_code = 200

    def __init__(self, body):
        self.body = body
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.content = self.text.encode("utf-8")

    def raise_for_status(self):
        pass

    def iter_content(self, size):
        return (self.content[i:i + size] for i in range(0, len(self.content), size))

    def close(self):
        pass

    def json(self):
        return self.body


class Session:
    def __init__(self, cars=None, metal=42.1, names=None, failing=()):
        self.cars, self.metal, self.names, self.failing = cars or page({}), metal, names, failing
        self.asked = []
        self.scale = dict(SCALE)
        self.metal_time = "2026-12-23T10:00:00Z"
        self.energy_days = ("2026-12-17", "2026-12-16", "2026-12-15")

    def get(self, url, headers=None, params=None, timeout=None, stream=False):
        if any(part in url for part in self.failing):
            raise TimeoutError
        if "showgroup" in url:
            return Reply(self.cars)
        if "seriesid" in url:
            assert params["api_key"] == "e"
            assert (params["sort[0][column]"], params["sort[0][direction]"]) == ("period", "desc")
            return Reply({"response": {"data": [{"period": day, "value": value}
                                                for day, value in zip(self.energy_days, ("91.5", None, 90.5))]}})
        symbol = url.rsplit("/", 1)[1]
        return Reply({"symbol": symbol, "currency": "USD", "price": self.metal * self.scale[symbol], "updatedAt": self.metal_time})

    def post(self, url, headers=None, json=None, timeout=None):
        self.asked.append(json)
        return Reply({"stop_reason": "end_turn", "content": [{"type": "text", "text": __import__("json").dumps({"names": self.names})}]})


def run(tmp_path, docs, session, now=NOW, env=None):
    written = {}
    mk.publish(docs.get, written.__setitem__, tmp_path, {"ENERGY_DATA_KEY": "e", **(env or {})}, session, now, lambda line: None)
    docs.update(written)
    return written


def test_dates_convert_and_the_page_time_is_tehran_time():
    assert mk.gregorian(1405, 9, 30) == date(2026, 12, 21)
    assert mk.gregorian(1405, 1, 1) == date(2026, 3, 21)
    assert mk.gregorian(1403, 12, 30) == date(2025, 3, 20)
    assert mk.updated_at(mk.soup_of(STAMP)) == "2026-12-21T12:40:32Z"


def test_first_run_writes_every_document(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    group = docs[mk.CARS]["groups"][0]
    assert [g["id"] for g in docs[mk.CARS]["groups"]] == ["domestic", "imported"]
    assert group["rows"][0] == {"id": "1", "make": {"en": "Iran Khodro", "fa": "ایران خودرو"},
                                "name": {"en": "Dena Plus MT6", "fa": "دنا پلاس MT6"}, "market": 3290000000,
                                "factory": 3015000000, "status": None, "previous": None, "photo": "dena-plus",
                                "specs": {"engineL": 1.7, "cylinders": 4, "turbo": False,
                                          "gearbox": {"type": "manual", "speeds": 6}},
                                "body": "sedan", "fuel": "petrol", "brand": "iran-khodro",
                                "model": {"en": "Dena", "fa": "دنا"}}
    assert docs[mk.HISTORY]["rows"]["1"] == [[DAY, 3290000000, 3015000000]]
    energy, metals = docs[mk.MARKETS]["groups"]
    assert (energy["rows"][0]["price"], energy["rows"][0]["previous"], energy["rows"][0]["asOf"]) \
        == (91.5, 90.5, "2026-12-17T00:00:00Z")
    assert {r["code"] for r in metals["rows"]} == {"silver", "platinum", "palladium", "copper"}
    assert metals["rows"][3]["unit"] == "pound"


def test_energy_is_absent_without_a_key(tmp_path):
    docs = {}
    mk.publish(docs.get, docs.__setitem__, tmp_path, {}, Session(failing=("seriesid",)), NOW, lambda line: None)
    assert [g["id"] for g in docs[mk.MARKETS]["groups"]] == ["metals"]


def test_the_log_counts_the_rows_of_each_group(tmp_path):
    lines = []
    mk.publish({}.get, {}.__setitem__, tmp_path, {"ENERGY_DATA_KEY": "e"}, Session(), NOW, lines.append)
    assert "markets: 3 energy, 4 metals" in lines
    mk.publish({}.get, {}.__setitem__, tmp_path, {"ENERGY_DATA_KEY": "e"}, Session(), NOW + 600, lines.append)
    assert lines.count("markets: 3 energy, 4 metals") == 1


def test_unchanged_sources_write_nothing_again(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    assert run(tmp_path, docs, Session(), NOW + 4000) == {}


def test_sources_are_not_asked_again_before_their_interval(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    session, asked = Session(), []
    session.get = lambda url, **kwargs: asked.append(url)
    assert run(tmp_path, docs, session, NOW + 600) == {}
    assert asked == []


def test_a_failing_source_keeps_the_last_good_group(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    before = json.dumps(docs, sort_keys=True)
    run(tmp_path, docs, Session(failing=("showgroup", "seriesid", "price")), NOW + 4000)
    assert json.dumps(docs, sort_keys=True) == before


def test_a_new_price_extends_the_history_and_sets_previous(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    later = STAMP.replace("۳۰ آذر", "۱ دی")
    run(tmp_path, docs, Session(page({0: "۳,۳۰۰,۰۰۰,۰۰۰"}, stamp=later)), NOW + 90000)
    assert docs[mk.HISTORY]["rows"]["1"] == [[DAY, 3290000000, 3015000000], ["2026-12-22", 3300000000, 3015000000]]
    assert len(docs[mk.HISTORY]["rows"]["2"]) == 1
    row = docs[mk.CARS]["groups"][0]["rows"][0]
    assert (row["market"], row["previous"]) == (3300000000, 3290000000)


def test_one_wild_price_is_held_and_a_page_of_them_is_refused(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    run(tmp_path, docs, Session(page({0: "۳۲,۹۰۰,۰۰۰,۰۰۰"})), NOW + 4000)
    assert docs[mk.CARS]["groups"][0]["rows"][0]["market"] == 3290000000
    wild = page(dict.fromkeys(range(110), "۳۲,۹۰۰,۰۰۰,۰۰۰"))
    assert run(tmp_path, docs, Session(wild), NOW + 8000) == {}


def test_a_short_page_is_refused():
    with pytest.raises(ValueError):
        mk.fetch_cars(Session(page({}, count=20)), "domestic")


def test_a_metal_jump_is_refused_and_previous_is_the_last_earlier_day(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    session = Session(metal=90.0)
    assert mk.MARKETS not in run(tmp_path, docs, session, NOW + 1000)
    session = Session(metal=43.0)
    session.metal_time = "2026-12-24T10:00:00Z"
    run(tmp_path, docs, session, NOW + 90000)
    silver = docs[mk.MARKETS]["groups"][1]["rows"][0]
    assert (silver["price"], silver["previous"]) == (43.0, 42.1)


def test_new_names_come_from_the_model_only_when_the_numbers_match(tmp_path):
    names = [{"n": 0, "en": "Car 1"}, {"n": 1, "en": "Car 9"}, {"n": 2, "en": "خودرو 3"}, {"n": 99, "en": "Car 99"}]
    docs, session = {}, Session(names=names)
    run(tmp_path, docs, session, env={"ANTHROPIC_API_KEY": "k"})
    rows = docs[mk.CARS]["groups"][0]["rows"]
    assert [r["name"]["en"] for r in rows[:4]] == ["Dena Plus MT6", "Car 1", "خودرو 2", "خودرو 3"]
    assert len(session.asked) == 1
    again = Session(names=names)
    run(tmp_path, docs, again, NOW + 4000, {"ANTHROPIC_API_KEY": "k"})
    assert again.asked == []
    assert docs[mk.CARS]["groups"][0]["rows"][1]["name"]["en"] == "Car 1"


def test_the_site_check_claims_the_new_documents():
    assert {"cars", "cars-history", "markets"} <= set(verify_sealed.relative_logicals(["core"], {"usd"}))


NEXT_DAY = STAMP.replace("۳۰ آذر", "۱ دی")
DAY_AFTER = STAMP.replace("۳۰ آذر", "۲ دی")


def first_row(docs):
    return docs[mk.CARS]["groups"][0]["rows"][0]


def test_a_hanging_source_does_not_delay_the_others(tmp_path, monkeypatch):
    monkeypatch.setattr(mk, "FETCH_SECONDS", 2)
    monkeypatch.setattr(mk, "STEP_SECONDS", 3)
    release, saved = threading.Event(), []

    class Hanging(Session):
        def get(self, url, **kwargs):
            saved.append(json.loads((tmp_path / mk.STATE_FILE).read_text(encoding="utf-8"))["tried"])
            if url.endswith("XAG"):
                release.wait(30)
            return super().get(url, **kwargs)

    docs, started = {}, time.monotonic()
    run(tmp_path, docs, Hanging())
    release.set()
    assert time.monotonic() - started < 10
    assert all(tried["metals"] == NOW for tried in saved)
    assert [g["id"] for g in docs[mk.CARS]["groups"]] == ["domestic", "imported"]
    energy, metals = docs[mk.MARKETS]["groups"]
    assert len(energy["rows"]) == 3
    assert [r["code"] for r in metals["rows"]] == ["platinum", "palladium", "copper"]


def test_a_missing_metal_keeps_its_last_row(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    session = Session(metal=43.0, failing=("XAG",))
    session.metal_time = "2026-12-24T10:00:00Z"
    run(tmp_path, docs, session, NOW + 90000)
    rows = docs[mk.MARKETS]["groups"][1]["rows"]
    assert [(r["code"], r["price"]) for r in rows[:2]] == [("silver", 42.1), ("platinum", 1290.0)]


def test_a_metal_that_returns_after_it_was_dropped_still_has_to_confirm_a_jump(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    run(tmp_path, docs, Session(failing=("XAG", "XPT", "XPD", "HG")), NOW + 5 * 86400)
    assert mk.group_of(docs[mk.MARKETS], "metals") is None
    session = Session()
    session.scale["XAG"] = 2
    for day, shown in ((29, False), (30, False), (31, True)):
        session.metal_time = f"2026-12-{day}T10:00:00Z"
        run(tmp_path, docs, session, NOW + (day - 23) * 86400)
        assert ("silver" in metal_rows(docs)) is shown


def test_the_document_is_emptied_when_every_group_is_too_old(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    written = run(tmp_path, docs, Session(failing=("XAG", "XPT", "XPD", "HG", "seriesid")), NOW + 40 * 86400)
    assert written[mk.MARKETS]["groups"] == []


def test_a_page_over_the_byte_cap_is_refused(monkeypatch):
    monkeypatch.setattr(mk, "MAX_PAGE_BYTES", 100)
    with pytest.raises(ValueError, match="too large"):
        mk.fetch_cars(Session(), "domestic")


def test_cars_are_skipped_without_the_parser_library(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "bs4", None)
    docs = {}
    run(tmp_path, docs, Session())
    assert mk.CARS not in docs and mk.HISTORY not in docs
    assert [g["id"] for g in docs[mk.MARKETS]["groups"]] == ["energy", "metals"]


def test_a_corrected_typo_recovers(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page({0: "۳۲,۹۰۰,۰۰۰,۰۰۰"})))
    run(tmp_path, docs, Session(page({}, stamp=NEXT_DAY)), NOW + 4000)
    assert first_row(docs)["market"] == 32900000000
    run(tmp_path, docs, Session(page({}, stamp=DAY_AFTER)), NOW + 8000)
    assert first_row(docs)["market"] == 3290000000


def test_a_real_large_move_is_accepted_on_a_later_page(tmp_path):
    docs, moved = {}, {0: "۷,۰۰۰,۰۰۰,۰۰۰"}
    run(tmp_path, docs, Session())
    run(tmp_path, docs, Session(page(moved, stamp=NEXT_DAY)), NOW + 4000)
    run(tmp_path, docs, Session(page(moved, stamp=NEXT_DAY)), NOW + 8000)
    assert first_row(docs)["market"] == 3290000000
    run(tmp_path, docs, Session(page(moved, stamp=DAY_AFTER)), NOW + 12000)
    assert first_row(docs)["market"] == 7000000000


def test_a_page_of_jumps_is_never_accepted_with_time(tmp_path):
    docs, wild = {}, dict.fromkeys(range(110), "۳۲,۹۰۰,۰۰۰,۰۰۰")
    run(tmp_path, docs, Session())
    run(tmp_path, docs, Session(page(wild, stamp=NEXT_DAY)), NOW + 4000)
    run(tmp_path, docs, Session(page(wild, stamp=STAMP.replace("۳۰ آذر", "۳۰ دی"))), NOW + 30 * 86400)
    assert first_row(docs)["market"] == 3290000000


def test_a_valid_change_survives_a_held_price_in_the_same_row(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    changed = page({0: "۳۲,۹۰۰,۰۰۰,۰۰۰"}, stamp=NEXT_DAY, second={0: "۳,۱۰۰,۰۰۰,۰۰۰"})
    run(tmp_path, docs, Session(changed), NOW + 4000)
    assert (first_row(docs)["market"], first_row(docs)["factory"]) == (3290000000, 3100000000)


def test_a_price_after_a_gap_is_compared_with_the_last_known_one(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    run(tmp_path, docs, Session(page({0: "ناموجود"}, stamp=NEXT_DAY)), NOW + 4000)
    assert (first_row(docs)["market"], first_row(docs)["previous"]) == (None, 3290000000)
    run(tmp_path, docs, Session(page({0: "۳۲,۹۰۰,۰۰۰,۰۰۰"}, stamp=DAY_AFTER)), NOW + 8000)
    assert first_row(docs)["market"] is None


def test_a_page_from_the_future_is_refused(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page({}, stamp=STAMP.replace("۳۰ آذر", "۵ دی"))))
    assert mk.CARS not in docs


def test_a_point_without_prices_keeps_the_earlier_point_of_that_day():
    history = {"1": [[DAY, 10, 9]]}
    group = {"second": "factory", "updatedAt": "2026-12-21T12:00:00Z", "rows": [{"id": "1", "market": None, "factory": None}]}
    assert mk.extend_history(history, group) == history


def test_history_is_capped_and_long_unseen_cars_are_dropped():
    old = [[f"2026-01-01-{n:03}", n + 1, 1] for n in range(130)]
    group = {"second": "factory", "updatedAt": "2026-12-21T12:00:00Z", "rows": [{"id": "1", "market": 500, "factory": 1}]}
    assert len(mk.extend_history({"1": old}, group)["1"]) == 120
    seen = {"2": "2026-06-01", "3": "2026-12-01"}
    kept = mk.pruned({"1": old, "2": old, "3": old, "4": old}, seen, [group], date(2026, 12, 21))
    assert set(kept) == {"1", "3", "4"}
    assert seen == {"1": "2026-12-21", "3": "2026-12-01", "4": "2026-12-21"}


def test_old_energy_data_is_refused(tmp_path):
    docs = {}
    session = Session()
    session.metal_time = "2027-02-01T10:00:00Z"
    run(tmp_path, docs, session, NOW + 40 * 86400)
    assert [g["id"] for g in docs[mk.MARKETS]["groups"]] == ["metals"]


def test_a_metal_whose_source_stopped_is_dropped_after_four_days(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    session = Session(failing=("XAG",))
    for days, codes in ((3, ["silver", "platinum", "palladium", "copper"]), (5, ["platinum", "palladium", "copper"])):
        session.metal_time = f"2026-12-{23 + days}T10:00:00Z"
        run(tmp_path, docs, session, NOW + days * 86400)
        assert list(metal_rows(docs)) == codes


@pytest.mark.parametrize("failing, days, left", [
    (("XAG", "XPT", "XPD", "HG", "seriesid"), 5, ["energy"]), (("seriesid",), 40, ["metals"])])
def test_a_group_whose_source_is_down_is_dropped_past_its_age(tmp_path, failing, days, left):
    docs = {}
    run(tmp_path, docs, Session())
    session = Session(failing=failing)
    session.metal_time = "2027-02-01T10:00:00Z"
    run(tmp_path, docs, session, NOW + days * 86400)
    assert [g["id"] for g in docs[mk.MARKETS]["groups"]] == left


def contracts(at="2026-12-23T18:00:00Z", codes=("brent", "wti", "natgas")):
    return {"credits": {"candles": {"en": "Contracts"}}, "markets": [
        {"id": code, "kind": "futures", "price": 88.0, "price_at": at, "change_percent": 10.0, "daily": {"t": ["a", "b"], "c": [70.0, 80.0]}}
        for code in codes]}


def test_energy_takes_the_newer_contract_prices_and_returns_to_the_official_ones(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    official = mk.group_of(docs[mk.MARKETS], "energy")
    docs[mk.INVEST_MARKETS] = contracts()
    run(tmp_path, docs, Session(), NOW + 4000)
    energy = mk.group_of(docs[mk.MARKETS], "energy")
    assert [g["id"] for g in docs[mk.MARKETS]["groups"]] == ["energy", "metals"]
    assert energy["credit"] == {"en": "Contracts"} and energy["updatedAt"] == "2026-12-23T18:00:00Z"
    assert energy["rows"][0] == {"code": "brent", "en": "Brent oil", "fa": "نفت برنت", "unit": "barrel", "quote": "usd",
                                 "price": 88.0, "previous": 80.0, "asOf": "2026-12-23T18:00:00Z"}
    del docs[mk.INVEST_MARKETS]
    run(tmp_path, docs, Session(failing=("seriesid",)), NOW + 8000)
    assert mk.group_of(docs[mk.MARKETS], "energy") == official


@pytest.mark.parametrize("found", [contracts("2026-12-16T18:00:00Z"), contracts(codes=("brent", "wti"))])
def test_older_or_incomplete_contract_prices_are_not_used(tmp_path, found):
    docs = {mk.INVEST_MARKETS: found}
    run(tmp_path, docs, Session())
    assert mk.group_of(docs[mk.MARKETS], "energy")["credit"] == mk.CREDITS["energy"]


def test_the_official_prices_are_saved_before_the_document_is_written(tmp_path):
    saved = []

    def write(name, doc):
        saved.append(json.loads((tmp_path / mk.STATE_FILE).read_text(encoding="utf-8")).get("energy", {}).get("credit"))

    mk.publish({}.get, write, tmp_path, {"ENERGY_DATA_KEY": "e"}, Session(), NOW, lambda line: None)
    assert saved[0] == mk.CREDITS["energy"]


def test_a_contract_price_without_a_change_has_no_previous():
    doc = contracts()
    del doc["markets"][0]["change_percent"]
    assert ["previous" in row for row in mk.contract_energy(doc)["rows"]] == [False, True, True]


def test_energy_older_than_the_published_day_is_refused(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    session = Session()
    session.energy_days = ("2026-12-12", "2026-12-11", "2026-12-10")
    run(tmp_path, docs, session, NOW + 4000)
    assert docs[mk.MARKETS]["groups"][0]["rows"][0]["asOf"] == "2026-12-17T00:00:00Z"


def car_group(group, market, second):
    column = mk.CAR_GROUPS[group][1]
    rows = [{"id": str(n), "market": market, column: second} for n in range(5)]
    return {"id": group, "second": column, "updatedAt": "2026-12-21T12:00:00Z", "rows": rows}


@pytest.mark.parametrize("group, market, second", [
    ("domestic", 48_000_000_000, 35_000_000_000), ("domestic", 480_000_000, 350_000_000),
    ("imported", 157_000_000_000, 102_000_000_000), ("imported", 1_570_000_000, 1_020_000_000),
    ("domestic", 4_800_000_000, 35_000_000_000), ("imported", None, 1_020_000_000)])
def test_a_first_page_with_implausible_prices_is_refused(group, market, second):
    with pytest.raises(ValueError, match="implausible"):
        mk.checked_cars(car_group(group, market, second), None, {}, {}, mk.parsed("2026-12-21T13:00:00Z"))


@pytest.mark.parametrize("group, market, second", [
    ("domestic", 4_800_000_000, 3_500_000_000), ("imported", 15_700_000_000, 10_200_000_000),
    ("imported", 15_700_000_000, None)])
def test_a_first_page_at_current_levels_is_accepted(group, market, second):
    fresh = car_group(group, market, second)
    assert mk.checked_cars(fresh, None, {}, {}, mk.parsed("2026-12-21T13:00:00Z")) == fresh


def test_a_correct_page_is_accepted_after_a_refused_first_page(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page(dict.fromkeys(range(110), "۳۲,۹۰۰,۰۰۰,۰۰۰"))))
    assert [g["id"] for g in docs[mk.CARS]["groups"]] == ["imported"]
    run(tmp_path, docs, Session(page({}, stamp=NEXT_DAY)), NOW + 4000)
    assert first_row(docs)["market"] == 3290000000
    assert docs[mk.CARS]["groups"][0]["id"] == "domestic"


def metal_rows(docs):
    return {r["code"]: r for r in mk.group_of(docs[mk.MARKETS], "metals")["rows"]}


def test_one_jumping_metal_keeps_its_row_and_the_others_update(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    before = metal_rows(docs)["silver"]
    session = Session(metal=43.0)
    session.scale["XAG"] = 2
    session.metal_time = "2026-12-23T11:00:00Z"
    run(tmp_path, docs, session, NOW + 1000)
    after = metal_rows(docs)
    assert after["silver"] == before
    assert [after[code]["price"] for code in ("platinum", "palladium", "copper")] == [1290.0, 860.0, 4.3]


@pytest.mark.parametrize("symbol, code, factor", [
    (symbol, code, factor) for symbol, code in (("XAG", "silver"), ("XPT", "platinum"), ("XPD", "palladium"), ("HG", "copper"))
    for factor in (10, 0.1)])
def test_an_implausible_first_metal_value_is_left_out(tmp_path, symbol, code, factor):
    docs, session = {}, Session()
    session.scale[symbol] *= factor
    run(tmp_path, docs, session)
    assert set(metal_rows(docs)) == {"silver", "platinum", "palladium", "copper"} - {code}


def quote(price, day, hour=10):
    return {"code": "silver", "en": "Silver", "fa": "نقره", "unit": "ounce", "quote": "usd", "price": price,
            "asOf": f"2026-12-{day}T{hour:02d}:00:00Z"}


def checked(kept, pending, price, day, hour=10, today=None):
    fresh = {"id": "metals", "rows": [quote(price, day, hour)]}
    now = mk.parsed(quote(price, today or day, hour)["asOf"])
    return mk.checked_metals(fresh, {"rows": [kept]}, pending, now, lambda line: None)["rows"][0]


def test_a_future_dated_quote_is_dropped_and_does_not_block_a_waiting_jump():
    kept, pending = quote(42.0, 10), {}
    checked(kept, pending, 60.0, 11)
    for price in (60.0, 42.5):
        assert checked(kept, pending, price, 25, today=11) == kept
    assert checked(kept, pending, 60.0, 12) == kept
    assert checked(kept, pending, 60.0, 13)["price"] == 60.0


def test_a_lasting_jump_is_accepted_on_the_third_day_and_not_before():
    kept, pending = quote(42.0, 10), {}
    for day, hour in ((10, 11), (10, 15), (11, 10), (11, 11), (11, 23)):
        assert checked(kept, pending, 60.0, day, hour) == kept
    assert checked(kept, pending, 61.0, 12) == {**quote(61.0, 12), "previous": 42.0}
    assert pending == {}


def test_many_quotes_on_one_day_never_confirm_a_jump():
    kept, pending = quote(42.0, 10), {}
    for hour in range(24):
        assert checked(kept, pending, 60.0, 14, hour) == kept


def test_a_return_to_the_kept_level_starts_the_count_again():
    kept, pending = quote(42.0, 10), {}
    checked(kept, pending, 60.0, 11)
    checked(kept, pending, 60.0, 12)
    kept = checked(kept, pending, 42.5, 13)
    assert kept["price"] == 42.5 and pending == {}
    assert checked(kept, pending, 60.0, 14) == kept


def test_another_level_starts_the_count_again():
    kept, pending = quote(42.0, 10), {}
    for day, price in ((11, 60.0), (12, 60.0), (13, 90.0), (14, 90.0)):
        assert checked(kept, pending, price, day) == kept
    assert checked(kept, pending, 90.0, 15)["price"] == 90.0


def test_a_move_that_keeps_drifting_is_still_accepted():
    kept, pending = quote(42.0, 10), {}
    checked(kept, pending, 60.0, 11)
    checked(kept, pending, 65.0, 12)
    assert checked(kept, pending, 70.0, 13)["price"] == 70.0


@pytest.mark.parametrize("price", [7.9, 251.0, 4200.0])
def test_a_value_outside_the_range_is_never_accepted(price):
    kept, pending = quote(42.0, 10), {}
    for day in range(11, 21):
        assert checked(kept, pending, price, day) == kept


def test_a_waiting_jump_is_remembered_between_publishes(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    for step, day in enumerate(("24", "25", "26"), 1):
        session = Session(metal=42.1)
        session.scale["XAG"] = 2
        session.metal_time = f"2026-12-{day}T10:00:00Z"
        assert metal_rows(docs)["silver"]["price"] == 42.1
        run(tmp_path, docs, session, NOW + step * 90000)
    assert metal_rows(docs)["silver"]["price"] == 84.2
