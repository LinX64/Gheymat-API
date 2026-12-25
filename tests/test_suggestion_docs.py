import base64
import json
from datetime import datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from suggestion_samples import NOW, Model, found_at, none_reply, reason, reply_for

import day_record as dr
import gheymat_seal
import headline_log
import suggestion_ask as sa
import suggestion_docs as sd
import suggestion_facts as sf
import suggestion_history as sh
import suggestion_market as sm
import suggestion_record as sr
from suggestion_score import DAY, HOUR, RULES, whole_hour

ENV = {"GHEYMAT_STATE_KEY": base64.b64encode(b"s" * 32).decode(), "ANTHROPIC_API_KEY": "key"}
ON = {"SUGGESTIONS_SHOW": "on", "SUGGESTION_FACTS_SHOW": "on"}
STATE = {"state": "passed", "looks": [], "paused": False, "next_look": None}
LATER = NOW + DAY + 200


def made_hours(start, prices):
    return {whole_hour(start) + i * HOUR: (p, p * 1.0001, p * 0.9999, p, 1.0) for i, p in enumerate(prices)}


@pytest.fixture(scope="module")
def two_days():
    patch = pytest.MonkeyPatch()
    patch.setattr(sf, "CHECK_DAYS", 20)
    facts = {m: sf.build(found_at(seed=ord(m[0]))) for m in sm.SOURCES}
    btc, eth, sol = (reply_for(facts[m]) for m in ("btc", "eth", "sol"))
    btc["reasons"][0]["level"] = facts["btc"]["levels"]["support"][0]["price"]
    ends = {"btc": btc["entry_low"], "eth": eth["invalidation"] * 0.99, "sol": sol["targets"][0] * 1.01}

    def source(session, code, moment):
        found = found_at(NOW, seed=ord(code[0]))
        if moment > NOW:
            entry = {"btc": btc, "eth": eth, "sol": sol}.get(code, {}).get("entry_high", facts[code]["price"])
            end = ends.get(code, facts[code]["price"])
            found["hours"] |= made_hours(NOW, [facts[code]["price"], *[entry] * 4, *[end] * 19])
            found["days"] = found_at(moment, seed=ord(code[0]))["days"]
            found["second"] = found["hours"]
        return found

    patch.setattr(sm, "SOURCES", dict.fromkeys(sm.SOURCES, source))
    news = [{"id": "n", "seen": facts["btc"]["biggest_move"]["from"], "category": "crypto", "text": "Short text",
             "en": "Short text", "fa": "متن کوتاه"}]
    patch.setattr(sr, "news_rows", lambda env: news)
    records = []
    price = facts["xrp"]["price"]
    watch = none_reply(buy_above=price + facts["xrp"]["atr_day"], reasons=[reason(against=True)])
    for i, replies in enumerate(({"btc": btc, "eth": eth, "sol": sol, "xrp": watch}, {"xrp": watch})):
        body = sr.build(ENV, Model(replies), records, [], iter([NOW + i * DAY, NOW + i * DAY + 90]).__next__, NOW + i * DAY)
        records.append(json.loads(json.dumps(body)))
    patch.undo()
    return records


def shown(records, monkeypatch, state=None, now=LATER):
    if state:
        records = [*records[:-1], {**records[-1], "gate": state}]
    return sd.ideas_doc(records, now)


def texts(node):
    if isinstance(node, dict):
        if "en" in node or "fa" in node:
            yield node
        for value in node.values():
            yield from texts(value)
    elif isinstance(node, list):
        for value in node:
            yield from texts(value)


def test_nothing_is_suggested_before_the_gate_has_passed(two_days, monkeypatch):
    doc = shown(two_days, monkeypatch)
    assert doc["setups"] == [] and doc["record"]["gate"]["state"] == "recording" and doc["open_count"] == 1
    for state in ({**STATE, "state": "failed"}, {**STATE, "paused": True}):
        assert shown(two_days, monkeypatch, state)["setups"] == []
    assert doc["results"] == doc["never_entered"] == [] and doc["result_stats"][0]["closed"] == 2
    assert shown(two_days, monkeypatch, {**STATE, "state": "failed"})["results"] == []
    assert len(shown(two_days, monkeypatch, {**STATE, "paused": True})["results"]) == 2


def test_an_open_idea_has_the_shape_of_the_app(two_days, monkeypatch):
    doc = shown(two_days, monkeypatch, STATE)
    setup, = doc["setups"]
    needed = {"id", "market_id", "direction", "confidence", "entry_low", "entry_high", "invalidation", "targets", "level_decimals",
              "published_at", "valid_until", "engine_version", "reasons"}
    assert needed <= set(setup) and setup["market_id"] == "btc" and setup["direction"] == "buy" and setup["state"] == "running"
    assert setup["confidence"] == "low" and setup["engine_version"] == sa.ENGINE
    for r in setup["reasons"]:
        assert {"id", "kind", "candle", "against", "short", "title", "detail"} <= set(r)
    assert "level" in setup["reasons"][0] and "level" not in setup["reasons"][1] and setup["reason_against"]["against"] is True
    assert datetime.fromisoformat(setup["published_at"]).utcoffset() is not None
    assert setup["sources"]["count"] == 2 and setup["sources"]["price_age_minutes"] == 16
    known = {"market": "btc", "side": setup["direction"], "price": setup["price_when_made"], "stop": setup["invalidation"],
             "made": setup["proof"]["made_unix"], "until": int(datetime.fromisoformat(setup["valid_until"]).timestamp()),
             **{k: setup[k] for k in ("entry_low", "entry_high", "targets")},
             **{k: setup["proof"][k] for k in ("model", "prompt", "rules", "input_hash", "salt")}}
    assert sa.digest(known) == setup["proof"]["hash"]


def test_an_old_or_withdrawn_idea_is_not_shown_but_counted(two_days, monkeypatch):
    late = shown(two_days, monkeypatch, STATE, two_days[-1]["made"] + 27 * HOUR)
    assert late["setups"] == [] and late["watching"] == []
    ident = two_days[0]["markets"]["btc"]["idea"]["id"]
    gone = shown([two_days[0], {**two_days[1], "withdrawn": [ident]}], monkeypatch, STATE)
    assert gone["setups"] == [] and gone["withdrawn_count"] == 1 and gone["open_count"] == 1
    assert gone["result_stats"][0]["made"] == 3


def test_results_hold_wins_and_losses_with_count_and_period(two_days, monkeypatch):
    doc = shown(two_days, monkeypatch, STATE)
    by_market = {r["market_id"]: r for r in doc["results"]}
    assert by_market["sol"]["won"] is True and by_market["eth"]["won"] is False and by_market["eth"]["change_percent"] < 0
    assert all(r["live"] and {"id", "closed_at", "proof"} <= set(r) for r in doc["results"])
    everything, *rows = doc["result_stats"]
    assert everything["closed"] == 2 and everything["running"] == 1 and "market_id" not in everything
    assert everything["from"] < everything["to"] and {r["market_id"] for r in rows} == set(sm.NAMES)
    assert {"return_percent", "worst_fall_percent", "holding_return_percent", "holding_worst_fall_percent"} <= set(rows[0])
    assert all(p["live"] is False for p in doc["past_tests"]) and len(doc["past_tests"]) == 8
    assert doc["compared_with"]["doing_nothing"]["total"] == 0 and doc["compared_with"]["random_entries"]["closed"] == 2


def test_an_idea_that_was_never_entered_stays_in_the_list(two_days, monkeypatch):
    first = json.loads(json.dumps(two_days[0]))
    idea = first["markets"]["btc"]["idea"]
    second = {**two_days[1], "settled": {}}
    idea |= {"entry_low": 1.0, "entry_high": 1.1, "stop": 0.5, "until": idea["made"] // HOUR * HOUR + 3 * HOUR}
    doc = shown([first, second], monkeypatch, STATE)
    assert [r["market_id"] for r in doc["never_entered"]] == ["btc"] and doc["result_stats"][0]["never_entered"] == 1


def test_watching_and_markets(two_days, monkeypatch):
    assert shown(two_days, monkeypatch)["watching"] == []
    doc = shown(two_days, monkeypatch, STATE)
    row = next(w for w in doc["watching"] if w["market_id"] == "xrp")
    assert row["buy_above"] > 0 and "sell_below" not in row and row["title"] == sd.QUIET and row["need"]["fa"]
    assert [m["id"] for m in doc["markets"]] == sorted(sm.NAMES)
    for market in doc["markets"]:
        assert [f["frame"] for f in market["frames"]] == ["1h", "4h", "1d"]
        for frame in market["frames"]:
            assert len({len(frame[k]) for k in ("t", *"ohlcv")}) == 1 and frame["t"] == sorted(frame["t"])


def test_every_text_has_both_languages(two_days, monkeypatch):
    found = [*texts(shown(two_days, monkeypatch, STATE)), *texts(sd.facts_doc(two_days, LATER))]
    assert len(found) > 10 and all(t["en"] and t["fa"] for t in found)
    assert not any(sa.promises(f"{t['en']} {t['fa']}") for t in found)


@pytest.mark.parametrize("said, closed, mean, expected", [
    ("high", 210, 0.5, "high"), ("high", 120, 0.5, "medium"), ("high", 90, 0.5, "low"), ("high", 210, -0.5, "low"),
    ("medium", 120, 0.5, "medium"), ("low", 210, 0.5, "low"), ("medium", 0, 0.5, "low")])
def test_confidence_comes_from_results(said, closed, mean, expected):
    ideas = [{"id": f"{i:03}", "market": "btc", "said": said, "made": NOW + i * DAY / 2} for i in range(closed)]
    results = [{"state": "closed", "r": mean + (i % 2 - 0.5) / 5, "closed_at": i} for i in range(closed)]
    track = {"ideas": ideas, "results": results}
    assert sd.measured(said, track, STATE, NOW) == expected
    assert sd.measured(said, track, {**STATE, "state": "recording"}, NOW) == "low"


def test_the_marked_candle_is_the_newest_one_at_the_level():
    found = {"input": {"candles": {"1d": [[1, 5, 1, 1, 1], [6, 8, 6, 7, 1], [1, 5, 1, 1, 1], [9, 9, 9, 9, 1]]}}}
    assert [sd.marked_candle(found, level) for level in (4, 7, 100, None)] == [2, 1, 3, 3]


def test_the_part_without_direction(two_days):
    doc = sd.facts_doc(two_days, LATER)
    first = sd.facts_doc(two_days[:1], NOW + 200)["markets"][0]
    assert [m["market_id"] for m in doc["markets"]] == sorted(sm.NAMES)
    assert first["biggest_move"]["news_at_that_time"][0]["title"] == {"en": "Short text", "fa": "متن کوتاه"}
    size = first["position_size"]
    side, example = size["cost_side"], size["example"]
    entry, stop = example["entry"], example["stop"]
    units = min(1000 / 100 / (abs(entry - stop) + side * (entry + stop)), 1000 / (entry * (1 + side)))
    assert units == pytest.approx(example["units"], abs=1e-3) and all(name in size["formula"] for name in size["inputs"])
    assert first["checks"]["live"] is False and {"levels", "ranges", "news"} <= set(first["checks"])
    assert not {"direction", "setups", "reasons"} & set(first)
    assert sd.facts_doc(two_days, LATER + 2 * DAY)["markets"] == []


def test_an_earlier_engine_stays_visible_but_apart(two_days, monkeypatch):
    old = {**two_days[0], "engine": "old"}
    doc = shown([old, two_days[1]], monkeypatch)
    assert doc["result_stats"][0]["made"] == 0 and doc["earlier_records"][0]["id"].startswith("old-")
    assert doc["earlier_records"][0]["closed"] == 2


def test_a_return_to_an_earlier_engine_is_a_new_record(two_days, monkeypatch):
    third = {**two_days[1], "day": "2027-01-17", "settled": {}, "baselines": []}
    doc = shown([two_days[0], {**two_days[1], "engine": "other"}, third], monkeypatch)
    assert doc["record"]["days"] == 1 and len(doc["earlier_records"]) == 2 and doc["result_stats"][0]["made"] == 0
    assert doc["earlier_records"][0]["closed"] == 2


def test_an_idea_without_prices_today_is_not_shown(two_days, monkeypatch):
    markets = {**two_days[1]["markets"], "btc": {"outcome": "source problem", "why": "late", "cost": 0.0}}
    doc = shown([two_days[0], {**two_days[1], "markets": markets}], monkeypatch, STATE)
    assert doc["setups"] == [] and doc["open_count"] == 1


def test_the_marked_candle_keeps_its_time_in_the_newest_frame(two_days):
    made, latest = (r["markets"]["btc"] for r in two_days)
    index = sd.shown_candle(made, None, latest)
    assert latest["times"]["1d"][index] == made["times"]["1d"][-1] and index == 58


def test_a_settled_result_does_not_follow_later_costs(two_days, monkeypatch):
    before = shown(two_days, monkeypatch, STATE)["results"]
    monkeypatch.setitem(RULES["costs_by_market"], "eth", {"side": 0.05, "sell_per_day": 0.0})
    assert shown(two_days, monkeypatch, STATE)["results"] == before and len(before) == 2


def test_each_document_has_its_own_switch_and_is_off_by_default(two_days):
    assert sd.documents({}, two_days, LATER) == {}
    assert set(sd.documents({"SUGGESTION_FACTS_SHOW": "on"}, two_days, LATER)) == {sd.FACTS}
    assert set(sd.documents(ON, two_days, LATER)) == {sd.IDEAS, sd.FACTS}
    assert sd.documents(ON, [], LATER) == {}
    assert set(sd.documents(ON, [{**two_days[0], "engine": "old"}], LATER)) == {sd.FACTS}


def test_documents_are_sealed_like_the_others(two_days, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    keys = headline_log.state_keys({"GHEYMAT_STATE_KEY": ENV["GHEYMAT_STATE_KEY"]}, sh.INFO)
    dr.keep({r["day"]: dr.sealed({**r, "previous": None}, keys) for r in two_days}, sh.OUT)
    sealer, lines = gheymat_seal.Sealer(b"p" * 32, Ed25519PrivateKey.generate()), []
    assert sd.main(ENV, lines.append, sealer) == 0 and not sd.OUT.exists()
    assert sd.main({**ENV, **ON}, lines.append, sealer, LATER) == 0
    assert lines == ["suggestion documents: off", "suggestion documents: 2"]
    opened = {name: gheymat_seal.load_published(sd.OUT, name, sealer) for name in (sd.IDEAS, sd.FACTS)}
    assert opened == json.loads(json.dumps(sd.documents(ON, two_days, LATER)))
    (sh.OUT / "2027-01-20.bin").write_bytes(b"broken")
    assert sd.main({**ENV, **ON}, lines.append, sealer, LATER) == 1 and "InvalidTag" not in lines[0]


def test_a_text_that_looks_like_a_promise_is_found():
    assert sa.promises("A sure win") and not sa.promises("A calm day")
