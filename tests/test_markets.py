import json
from datetime import date

import pytest

import gheymat_markets as mk
import verify_sealed

NOW = 1798040000.0
STAMP = '<div class="group-refreshdate-wrapper">دوشنبه ۳۰ آذر ۱۴۰۵ ساعت ۱۶:۱۰:۳۲</div>'
DAY = "2026-12-21"


def page(prices, count=110, stamp=STAMP):
    rows = "".join(
        f'<tr><td class="entryrtl"><a href="x">{"دنا پلاس MT6" if n == 0 else f"خودرو {n}"}</a></td><td><span>{prices.get(n, "۳,۲۹۰,۰۰۰,۰۰۰")}</span></td>'
        f'<td><span>۳,۰۱۵,۰۰۰,۰۰۰</span></td><td><a href="?iid={n + 1}">c</a></td></tr>' for n in range(count))
    return f'{stamp}<table><tr class="catsection"><td>ایران خودرو</td></tr>{rows}</table>'


class Reply:
    status_code = 200

    def __init__(self, body):
        self.body = body
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.content = self.text.encode("utf-8")

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class Session:
    def __init__(self, cars=None, metal=42.1, names=None, failing=()):
        self.cars, self.metal, self.names, self.failing = cars or page({}), metal, names, failing
        self.asked = []
        self.metal_time = "2026-12-23T10:00:00Z"

    def get(self, url, headers=None, params=None, timeout=None):
        if any(part in url for part in self.failing):
            raise TimeoutError
        if "showgroup" in url:
            return Reply(self.cars)
        if "seriesid" in url:
            assert params["api_key"] == "e"
            return Reply({"response": {"data": [{"period": "2026-12-17", "value": "91.5"}, {"period": "2026-12-16", "value": None},
                                                {"period": "2026-12-15", "value": 90.5}]}})
        symbol = url.rsplit("/", 1)[1]
        return Reply({"symbol": symbol, "currency": "USD", "price": self.metal, "updatedAt": self.metal_time})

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
    assert mk.updated_at(STAMP) == "2026-12-21T12:40:32Z"


def test_first_run_writes_every_document(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    group = docs[mk.CARS]["groups"][0]
    assert [g["id"] for g in docs[mk.CARS]["groups"]] == ["domestic", "imported"]
    assert group["rows"][0] == {"id": "1", "make": {"en": "Iran Khodro", "fa": "ایران خودرو"},
                                "name": {"en": "Dena Plus MT6", "fa": "دنا پلاس MT6"}, "market": 3290000000,
                                "factory": 3015000000, "status": None, "previous": None}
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


def test_unchanged_sources_write_nothing_again(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    assert run(tmp_path, docs, Session(), NOW + 4000) == {}


def test_sources_are_not_asked_again_before_their_interval(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    session = Session()
    session.get = lambda *a, **k: pytest.fail("asked too early")
    assert run(tmp_path, docs, session, NOW + 600) == {}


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
    wild = page({n: "۳۲,۹۰۰,۰۰۰,۰۰۰" for n in range(110)})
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
