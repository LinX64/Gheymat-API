import json
from datetime import UTC, datetime

import pytest

import gheymat_markets as mk
import gheymat_seal
import invest_markets as im
import verify_sealed

NOW = datetime(2026, 12, 23, 18, 0, tzinfo=UTC).timestamp()


def cube(day, usd, gbp=0.8, jpy=160.0):
    rates = {"USD": usd, "GBP": gbp, "JPY": jpy, "CHF": 0.9, "AUD": 1.6, "CAD": 1.5, "NZD": 1.8}
    return f'<Cube time="{day}">' + "".join(f'<Cube currency="{c}" rate="{r}"/>' for c, r in rates.items()) + "</Cube>"


XML = ('<?xml version="1.0" encoding="UTF-8"?><e:Envelope xmlns:e="urn:e" xmlns="urn:r"><Cube>'
       + cube("2026-12-23", 1.1) + cube("2026-12-22", 1.0) + "</Cube></e:Envelope>")
MOOD = {"data": [{"value": "15", "timestamp": str(int(NOW) - 3600)}, {"value": "20", "timestamp": str(int(NOW) - 90000)}]}
GOLD = {"symbol": "XAU", "currency": "USD", "price": 3636.989, "updatedAt": "2026-12-23T17:00:00Z"}


class Reply:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body

    def iter_content(self, size):
        yield self.body.encode("utf-8")

    def close(self):
        pass


class Session:
    def __init__(self, gold=GOLD, xml=XML, mood=MOOD, failing=(), candles=None):
        self.replies = {"XAU": gold, "eurofxref": xml, "fng": mood}
        self.failing, self.asked, self.candles = failing, [], candles

    def post(self, url, json, timeout):
        if self.candles is None:
            raise TimeoutError
        ask = json["req"]
        return Reply(self.candles(ask["coin"], ask["interval"], ask["startTime"] // 1000, ask["endTime"] // 1000))

    def get(self, url, **kwargs):
        part = next(p for p in self.replies if p in url)
        self.asked.append(part)
        if part in self.failing:
            raise TimeoutError
        return Reply(self.replies[part])


def feed(metal_day="2026-12-23", ounce=3640.0):
    return {
        "v1/latest": {"rates": [{"code": "ounce", "price": ounce}]},
        "v1/history/ounce": {"points": [{"date": "2026-12-21", "price": 3600.0}, {"date": "2026-12-22", "price": 3610.0},
                                        {"date": "2026-12-23", "price": 3640.0}]},
        mk.MARKETS: {"groups": [
            {"id": "energy", "credit": mk.CREDITS["energy"], "rows": [{"code": "brent", "price": 91.5, "asOf": "2026-12-18T00:00:00Z"}]},
            {"id": "metals", "rows": [{"code": "silver", "price": 42.1, "asOf": f"{metal_day}T10:00:00Z"}]}]}}


def run(tmp_path, docs, session, now=NOW, switch="on"):
    (tmp_path / mk.STATE_FILE).write_text(json.dumps(
        {"series": {"brent": [["2026-12-17", 90.0], ["2026-12-18", 91.5]]}}))
    written = {}
    im.publish(tmp_path / "out", tmp_path, docs.get, written.__setitem__, None, {im.SWITCH: switch}, session, now,
               lambda line: None)
    docs.update(written)
    return written


def rows(docs):
    return {r["id"]: r for r in docs[im.DOCUMENT]["markets"]}


def test_every_section_is_published(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session())
    doc, found = docs[im.DOCUMENT], rows(docs)
    assert list(found) == ["gold", "silver", "brent", "eurusd", "gbpusd", "usdjpy", "gbpjpy"]
    assert found["gold"] == {"id": "gold", "group": "metals", "kind": "spot", "price": 3636.99,
                             "price_at": "2026-12-23T17:00:00Z", "decimals": 2, "change_percent": 0.83,
                             "daily": {"t": ["2026-12-21T00:00:00Z", "2026-12-22T00:00:00Z"], "c": [3600.0, 3610.0]},
                             "credit": "metals"}
    assert "daily" not in found["silver"] and "change_percent" not in found["silver"]
    assert found["brent"]["change_percent"] == 1.67 and found["brent"]["daily"]["c"] == [90.0, 91.5]
    assert found["eurusd"]["price"] == 1.1 and found["eurusd"]["change_percent"] == 10.0
    assert found["eurusd"]["price_at"] == "2026-12-23T15:00:00Z"
    assert found["gbpjpy"]["price"] == 200.0 and found["usdjpy"]["price"] == 145.45
    assert [r["change_percent"] for r in doc["currency_strength"]] == [1.43] * 7 + [-9.09]
    assert doc["currency_strength"][-1]["code"] == "USD"
    assert doc["currency_strength_at"] == "2026-12-23T15:00:00Z"
    assert doc["fear_greed"] == {"value": 15, "yesterday": 20, "at": "2026-12-23T17:00:00Z", "credit": "fear_greed"}
    assert doc["events"][0] == {"id": "us-jobs-2027-01-08", "at": "2027-01-08T13:30:00Z", "all_day": False,
                                "category": "data", "title": {"en": "US jobs report", "fa": "گزارش اشتغال آمریکا"},
                                "credit": "bls"}
    assert set(doc["credits"]) == {"metals", "energy", "forex", "fear_greed", "fed", "ecb", "bls"}


def test_own_closes_start_a_series_after_two_days(tmp_path):
    for day, price, now in (("2026-12-21", 40.0, NOW - 172800), ("2026-12-22", 41.0, NOW - 86400),
                            ("2026-12-23", 42.1, NOW)):
        docs = feed(day)
        docs[mk.MARKETS]["groups"][1]["rows"][0]["price"] = price
        run(tmp_path, docs, Session(), now)
    silver = rows(docs)["silver"]
    assert silver["daily"]["c"] == [40.0, 41.0] and silver["change_percent"] == 2.68


def test_gold_has_no_series_when_the_two_ounce_prices_disagree(tmp_path):
    docs = feed(ounce=3400.0)
    run(tmp_path, docs, Session())
    gold = rows(docs)["gold"]
    assert gold["price"] == 3636.99 and "daily" not in gold and "change_percent" not in gold


def test_a_failed_source_keeps_its_value_and_time_and_the_others_still_publish(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session(failing=("fng",)))
    assert "fear_greed" not in docs[im.DOCUMENT] and "eurusd" in rows(docs)
    run(tmp_path, docs, Session(), NOW + 4000)
    before = docs[im.DOCUMENT]
    assert run(tmp_path, docs, Session(failing=("XAU", "eurofxref", "fng")), NOW + 8000) == {}
    assert docs[im.DOCUMENT] == before


def test_sources_are_not_asked_again_before_their_interval(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session())
    early = Session()
    run(tmp_path, docs, early, NOW + 600)
    assert early.asked == []
    later = Session()
    run(tmp_path, docs, later, NOW + 1000)
    assert later.asked == ["XAU"]


def test_stale_values_are_left_out(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session())
    run(tmp_path, docs, Session(failing=("XAU", "eurofxref", "fng")), NOW + 20 * 86400)
    doc = docs[im.DOCUMENT]
    assert doc["markets"] == [] and doc["currency_strength"] == [] and "fear_greed" not in doc
    assert doc["events"]


@pytest.mark.parametrize("session", [
    Session(gold={"symbol": "XAG", "currency": "USD", "price": 3600, "updatedAt": "2026-12-23T17:00:00Z"},
            xml="<html>", mood={"data": []}),
    Session(gold={}, xml='<!DOCTYPE x [<!ENTITY a "b">]><x/>', mood={"data": [{"value": "900", "timestamp": "1"}] * 2}),
])
def test_malformed_payloads_leave_only_their_own_sections_out(tmp_path, session):
    docs = feed()
    run(tmp_path, docs, session)
    assert list(rows(docs)) == ["silver", "brent"]
    assert docs[im.DOCUMENT]["currency_strength"] == [] and "fear_greed" not in docs[im.DOCUMENT]


def test_the_switch_off_removes_the_document_and_asks_nothing(tmp_path):
    published = tmp_path / "out" / im.DOCUMENT
    published.parent.mkdir(parents=True)
    published.write_text("{}")
    session = Session()
    assert run(tmp_path, feed(), session, switch="") == {}
    assert not published.exists() and session.asked == []
    state = json.loads((tmp_path / im.STATE_FILE).read_text(encoding="utf-8"))
    assert state["closes"] == {"silver": {"2026-12-23": 42.1}}


@pytest.mark.parametrize(("price_at", "previous"), [("2026-12-19T10:00:00Z", 1.0), ("2026-12-21T10:00:00Z", 2.0)])
def test_weekend_quotes_are_not_daily_closes(price_at, previous):
    closes = {"2026-12-17": 1.0, "2026-12-18": 2.0, "2026-12-19": 3.0, "2026-12-20": 4.0}
    assert im.closed(closes, price_at)[0] == previous


def test_energy_keeps_its_series_in_the_state_and_out_of_the_markets_rows():
    class Energy:
        def get(self, url, **kwargs):
            assert kwargs["params"]["length"] == 400
            return Reply({"response": {"data": [{"period": "2026-12-17", "value": 90},
                                                {"period": "bad", "value": 1}, {"period": "2026-12-18", "value": 91}]}})

    state = {"tried": {"metals": NOW, "domestic": NOW, "imported": NOW}}
    found = mk.fetch_due(Energy(), state, lambda: None, NOW, "e", lambda line: None)
    assert all("series" not in row for row in found["energy"]["rows"])
    assert state["series"]["brent"] == [("2026-12-17", 90.0), ("2026-12-18", 91.0)]


def at(day, hour=12):
    return datetime(2026, 12, day, hour, tzinfo=UTC).timestamp()


def silver_run(tmp_path, day, price, now):
    docs = feed(f"2026-12-{day}")
    docs[mk.MARKETS]["groups"][1]["rows"][0]["price"] = price
    run(tmp_path, docs, Session(), now)
    closes = json.loads((tmp_path / im.STATE_FILE).read_text(encoding="utf-8"))["closes"]["silver"]
    return rows(docs).get("silver"), closes


def test_lost_state_gets_the_metal_history_back_from_the_published_document(tmp_path):
    published = {}
    for day, price in ((21, 40.0), (22, 41.0), (23, 42.1)):
        docs = feed(f"2026-12-{day}")
        docs[mk.MARKETS]["groups"][1]["rows"][0]["price"] = price
        docs.update(published)
        published.update(run(tmp_path, docs, Session(), at(day)))
    (tmp_path / im.STATE_FILE).unlink()
    docs = feed("2026-12-24")
    docs[mk.MARKETS]["groups"][1]["rows"][0]["price"] = 43.0
    docs.update(published)
    run(tmp_path, docs, Session(), at(24))
    silver = rows(docs)["silver"]
    assert silver["daily"]["c"] == [40.0, 41.0, 42.1] and silver["change_percent"] == 2.14
    assert list(json.loads((tmp_path / im.STATE_FILE).read_text(encoding="utf-8"))["closes"]) == ["silver"]


def test_a_published_row_without_a_series_still_gives_its_last_price_back(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session())
    (tmp_path / im.STATE_FILE).unlink()
    later = feed("2026-12-24")
    later[mk.MARKETS]["groups"][1]["rows"][0]["price"] = 43.0
    later[im.DOCUMENT] = docs[im.DOCUMENT]
    run(tmp_path, later, Session(), at(24))
    assert rows(later)["silver"]["change_percent"] == 2.14


def test_kept_closes_are_not_replaced_by_the_published_ones():
    state = {"closes": {"silver": {"2026-12-22": 39.0}}}
    row = {"id": "silver", "price": 42.1, "price_at": "2026-12-23T10:00:00Z"}
    im.restore_closes(state, {im.DOCUMENT: {"markets": [row]}}.get)
    assert state == {"closes": {"silver": {"2026-12-22": 39.0}}}


def test_an_unreadable_published_document_does_not_stop_the_recording(tmp_path):
    docs = {**feed(), im.DOCUMENT: {"markets": [{"id": "silver"}]}}
    run(tmp_path, docs, Session())
    state = json.loads((tmp_path / im.STATE_FILE).read_text(encoding="utf-8"))
    assert state["closes"] == {"silver": {"2026-12-23": 42.1}}


def test_gold_has_no_change_when_the_last_weekday_close_is_missing(tmp_path):
    docs = feed()
    docs["v1/history/ounce"] = {"points": [{"date": "2026-12-18", "price": 3600.0}, {"date": "2026-12-21", "price": 3610.0}]}
    run(tmp_path, docs, Session())
    gold = rows(docs)["gold"]
    assert "change_percent" not in gold and gold["daily"]["c"] == [3600.0, 3610.0]


def test_gold_has_no_change_when_the_quote_was_not_fetched_lately(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session())
    run(tmp_path, docs, Session(failing=("XAU",)), NOW + 7300)
    gold = rows(docs)["gold"]
    assert gold["price"] == 3636.99 and "change_percent" not in gold and "daily" in gold


def test_an_unchanged_price_over_a_weekend_keeps_its_time(tmp_path):
    silver_run(tmp_path, 18, 41.0, at(18))
    silver, closes = silver_run(tmp_path, 19, 41.0, at(19))
    assert silver["price_at"] == "2026-12-18T10:00:00Z" and list(closes) == ["2026-12-18"]


def test_a_weekday_holiday_adds_no_flat_close(tmp_path):
    silver_run(tmp_path, 17, 40.0, at(17))
    silver_run(tmp_path, 18, 41.0, at(18))
    silver, closes = silver_run(tmp_path, 21, 41.0, at(21))
    assert silver["price_at"] == "2026-12-18T10:00:00Z" and silver["change_percent"] == 2.5
    silver, closes = silver_run(tmp_path, 22, 42.0, at(22))
    assert list(closes) == ["2026-12-17", "2026-12-18", "2026-12-22"] and "change_percent" not in silver


def test_a_price_first_seen_on_a_saturday_belongs_to_friday(tmp_path):
    silver, closes = silver_run(tmp_path, 19, 41.0, at(19))
    assert silver["price_at"] == "2026-12-18T22:00:00Z" and list(closes) == ["2026-12-18"]


def test_the_last_friday_price_first_seen_on_saturday_replaces_the_friday_close(tmp_path):
    silver_run(tmp_path, 17, 40.0, at(17))
    silver_run(tmp_path, 18, 41.0, at(18))
    silver, closes = silver_run(tmp_path, 19, 41.5, at(19))
    assert silver["price_at"] == "2026-12-18T22:00:00Z" and silver["change_percent"] == 3.75
    assert closes == {"2026-12-17": 40.0, "2026-12-18": 41.5}


def test_christmas_and_its_weekend_belong_to_the_last_session(tmp_path):
    silver_run(tmp_path, 24, 43.0, at(24))
    silver_run(tmp_path, 25, 43.5, at(25))
    silver, closes = silver_run(tmp_path, 26, 43.5, at(26))
    assert silver["price_at"] == "2026-12-24T22:00:00Z" and closes == {"2026-12-24": 43.5}
    silver, _ = silver_run(tmp_path, 28, 44.0, at(28))
    assert silver["change_percent"] == 1.15


@pytest.mark.parametrize(("stamp", "expected"), [
    ("2026-12-18T21:59:00Z", "2026-12-18T21:59:00Z"),
    ("2026-12-18T23:30:00Z", "2026-12-18T22:00:00Z"),
    ("2026-12-20T22:59:00Z", "2026-12-18T22:00:00Z"),
    ("2026-12-20T23:30:00Z", "2026-12-20T23:30:00Z"),
    ("2027-06-12T04:30:00Z", "2027-06-11T21:00:00Z"),
    ("2027-01-01T04:30:00Z", "2026-12-31T22:00:00Z"),
])
def test_prices_seen_while_closed_get_the_last_session_end(stamp, expected):
    assert im.traded_at(stamp) == expected


def test_times_follow_summer_time():
    found = {e["id"]: e["at"] for e in im.events(datetime(2026, 12, 23, tzinfo=UTC))}
    assert found["fed-2027-06-09"] == "2027-06-09T18:00:00Z"
    assert found["ecb-2027-06-10"] == "2027-06-10T12:15:00Z"
    assert im.published_at("2027-06-09") == "2027-06-09T14:00:00Z"


def test_the_switch_off_removes_the_sealed_document(tmp_path):
    sealer = gheymat_seal.Sealer(bytes(range(32)), gheymat_seal.Ed25519PrivateKey.generate())
    sealed = tmp_path / "out" / sealer.opaque_path(im.DOCUMENT)
    sealed.parent.mkdir(parents=True)
    sealed.write_text("{}")
    im.publish(tmp_path / "out", tmp_path, {}.get, {}.__setitem__, sealer, {}, Session(), NOW, lambda line: None)
    assert not sealed.exists()


def test_the_site_check_claims_the_document():
    assert "invest/markets" in verify_sealed.relative_logicals(["core"], {"usd"})


def test_forex_keeps_earlier_days_and_asks_for_the_long_history_once_a_day(tmp_path):
    docs = feed()
    first = Session()
    run(tmp_path, docs, first)
    assert first.asked.count("eurofxref") == 2
    later = Session(xml=XML.replace(cube("2026-12-22", 1.0), cube("2026-12-19", 0.9)))
    run(tmp_path, docs, later, NOW + 4000)
    assert later.asked.count("eurofxref") == 1
    assert rows(docs)["eurusd"]["daily"]["t"] == [f"2026-12-{day}T00:00:00Z" for day in (19, 22, 23)]


def test_kept_forex_days_stop_at_the_limit():
    days = [[f"2020-01-{day:02d}", {"USD": 1.0}] for day in range(1, 11)]
    assert im.kept_days(days[:8], days[6:])[-1] == days[-1] and len(im.kept_days(days[:8], days[6:])) == 10
    assert len(im.kept_days([["2019-01-01", {}]] * 1 + [[f"d{n:04d}", {}] for n in range(im.KEPT_DAYS)], [])) == im.KEPT_DAYS


def test_a_metal_without_a_saved_close_takes_its_change_from_the_row(tmp_path):
    docs = feed()
    docs[mk.MARKETS]["groups"][1]["rows"][0]["previous"] = 40.0
    run(tmp_path, docs, Session())
    assert rows(docs)["silver"]["change_percent"] == 5.25 and "daily" not in rows(docs)["silver"]


@pytest.mark.parametrize("state", [
    {"seen": {"silver": [42.1, "2026-12-18T15:00:00Z"]}},
    {"seen": {"silver": [42.1, "2026-12-19T10:00:00Z"]}, "closes": {"silver": {"2026-12-15": 40.0}}}])
def test_the_row_change_is_not_used_for_an_older_price_or_beside_saved_closes(state):
    row = {"code": "silver", "price": 42.1, "asOf": "2026-12-19T10:00:00Z", "previous": 40.0}
    found = im.metal_markets(state, {mk.MARKETS: {"groups": [{"id": "metals", "rows": [row]}]}}.get,
                             datetime(2026, 12, 19, 11, tzinfo=UTC))
    assert [m["id"] for m in found] == ["silver"] and "change_percent" not in found[0]


CANDLE_PRICES = {"xyz:BRENTOIL": 88.0, "xyz:CL": 80.0, "xyz:NATGAS": 2.75, "xyz:COPPER": 5.5, "xyz:GOLD": 3600.0, "xyz:EUR": 1.06}


def candles(coin, frame, start, end, last=None):
    step = im.CANDLE_SECONDS[frame]
    price = CANDLE_PRICES.get(coin, 1.5)
    times = range(end // step * step - 4 * step, end // step * step + 1, step)
    return [{"t": t * 1000, "o": str(price), "h": str(price * 1.01), "l": str(price * 0.99),
             "c": str(last if last and t == times[-1] else price * (1 + n / 100)), "v": "12.5", "n": 3}
            for n, t in enumerate(times)]


def test_candles_give_fresh_energy_and_copper_rows_and_frames_for_the_rest(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session(candles=candles))
    found = rows(docs)
    assert list(found) == ["gold", "silver", "copper", "brent", "wti", "natgas", "eurusd", "gbpusd", "usdjpy", "gbpjpy"]
    brent = found["brent"]
    assert (brent["kind"], brent["group"], brent["credit"], brent["price"]) == ("futures", "energy", "candles", 91.52)
    assert brent["price_at"] == "2026-12-23T18:00:00Z" and brent["change_percent"] == 0.97
    assert brent["daily"]["t"] == [f"2026-12-{day}T00:00:00Z" for day in (17, 18, 21, 22)]
    assert brent["daily"]["c"] == [90.0, 91.5, 89.76, 90.64] and brent["chart_credit"] == "energy"
    assert [(f["frame"], len(f["t"]), sorted(f)) for f in brent["frames"]] == [
        ("1h", 5, ["c", "frame", "h", "l", "o", "t", "v"]), ("1d", 2, ["c", "frame", "h", "l", "o", "t", "v"])]
    assert brent["frames"][0]["v"] == [12.5] * 5
    copper = found["copper"]
    assert (copper["group"], copper["kind"], len(copper["daily"]["t"])) == ("metals", "futures", 2) and "chart_credit" not in copper
    gold = found["gold"]
    assert (gold["kind"], gold["credit"], gold["chart_credit"], gold["price"]) == ("spot", "metals", "candles", 3636.99)
    assert gold["daily"]["c"] == [3600.0, 3610.0] and [f["frame"] for f in gold["frames"]] == ["1h", "1d"]
    assert "frames" in found["eurusd"] and found["eurusd"]["kind"] == "forex"
    assert not any("frames" in found[name] or "chart_credit" in found[name] for name in ("silver", "gbpusd", "usdjpy", "gbpjpy"))
    assert "candles" in docs[im.DOCUMENT]["credits"]


def test_the_energy_history_stays_official_after_the_markets_document_takes_contract_prices(tmp_path):
    docs = feed()
    official = mk.group_of(docs[mk.MARKETS], "energy")
    contracts = {"id": "energy", "credit": im.CREDITS["candles"], "rows": [{"code": "brent", "price": 88.0, "asOf": "2026-12-23T18:00:00Z"}]}
    docs[mk.MARKETS]["groups"][0] = contracts
    found = im.energy_markets({"energy": official, "series": {"brent": [["2026-12-17", 90.0], ["2026-12-18", 91.5]]}}, docs.get,
                              datetime.fromtimestamp(NOW, UTC))
    assert (found[0]["price"], found[0]["credit"], found[0]["daily"]["c"]) == (91.5, "energy", [90.0, 91.5])
    assert im.energy_markets({}, docs.get, datetime.fromtimestamp(NOW, UTC)) == []


def test_without_candles_the_document_is_as_before_and_the_log_says_so(tmp_path):
    docs, lines = feed(), []
    (tmp_path / mk.STATE_FILE).write_text(json.dumps({"series": {"brent": [["2026-12-17", 90.0], ["2026-12-18", 91.5]]}}))
    im.publish(tmp_path / "out", tmp_path, docs.get, docs.__setitem__, None, {im.SWITCH: "on"}, Session(), NOW, lines.append)
    found = rows(docs)
    assert (found["brent"]["kind"], found["brent"]["credit"]) == ("spot", "energy") and "copper" not in found
    assert not any("frames" in row or "chart_credit" in row for row in found.values())
    assert "invest markets: candles unavailable for 11 markets" in lines and "candles" not in docs[im.DOCUMENT]["credits"]


def test_old_or_wild_candles_price_nothing(tmp_path):
    docs = feed()
    run(tmp_path, docs, Session(candles=candles))
    run(tmp_path, docs, Session(), NOW + 5 * 86400)
    assert "copper" not in rows(docs) and "frames" not in rows(docs).get("brent", {})
    wild = feed()
    run(tmp_path, wild, Session(candles=lambda *ask: candles(*ask, last=900.0)), NOW + 6 * 86400)
    brent = rows(wild)["brent"]
    assert "copper" not in rows(wild) and (brent["kind"], brent["price"], len(brent["daily"]["t"])) == ("spot", 91.5, 2)
    assert "frames" not in brent and "chart_credit" not in brent and "candles" not in wild[im.DOCUMENT]["credits"]


def test_a_day_counts_only_when_it_had_ended_at_the_fetch_and_weekends_never_count():
    friday, hour = datetime(2026, 12, 18, tzinfo=UTC).timestamp(), 3600
    days = [[friday + n * 86400, 1.0, 1.0, 1.0, 90.0 + n, 5.0] for n in range(4)]
    monday = datetime(2026, 12, 21, 10, tzinfo=UTC)
    found = {"1d": days, "1d_at": friday + 86400 + hour, "1h": [[monday.timestamp(), 1.0, 1.0, 1.0, 99.0, 5.0]],
             "1h_at": monday.timestamp() + 60}
    assert [row[4] for row in im.closed_days(found, monday.date())] == [90.0]
    found["1d_at"] = monday.timestamp()
    assert [row[4] for row in im.closed_days(found, monday.date())] == [90.0]
    row = im.candle_market(found, "brent", monday)
    assert (row["price"], row["change_percent"], row["price_at"]) == (99.0, 10.0, "2026-12-21T10:01:00Z")
    assert im.candle_market({**found, "1d": days[1:]}, "brent", monday).get("change_percent") is None


def test_a_newer_price_of_our_own_is_not_replaced_by_an_older_candle():
    moment = datetime(2026, 12, 23, 18, tzinfo=UTC)
    old = moment.timestamp() - 2 * 86400
    state = {"candles": {"brent": {"1h": [[old, 1.0, 1.0, 1.0, 88.0, 5.0]], "1h_at": old + 60, "1d": [], "1d_at": old}}}
    ours = {"id": "brent", "group": "energy", "kind": "spot", "price": 91.5, "price_at": "2026-12-23T00:00:00Z", "decimals": 2,
            "credit": "energy"}
    assert im.with_candles([ours], state, moment) == [ours]


def test_a_bad_candle_is_refused():
    reply = Session(candles=lambda *ask: [{**candles(*ask)[0], "l": "0"}])
    with pytest.raises(ValueError):
        im.fetch_candles(reply, "xyz:GOLD", "1h", NOW)
