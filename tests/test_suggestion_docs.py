import base64
import hashlib
import json
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest
import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from suggestion_samples import ENV, LATER, NOW, Hub, two_day_records
from suggestion_samples import both as card_text
from test_live_first import both, run_main

import day_record as dr
import make_invest_sample as sample
import feed_publish
import gheymat_markets
import gheymat_seal
import gheymat_snapshot
import headline_log
import suggestion_ask as sa
import suggestion_docs as sd
import suggestion_history as sh
import suggestion_market as sm
import suggestion_record as sr
import verify_sealed
from suggestion_score import DAY, HOUR, first_hour, whole_hour

KEYS = headline_log.state_keys({"GHEYMAT_STATE_KEY": ENV["GHEYMAT_STATE_KEY"]}, sh.INFO)
PUBLISH = (Path(__file__).resolve().parents[1] / ".github/workflows/gheymat-latest.yml").read_text()
ON = {"SUGGESTIONS_SHOW": "on", "SUGGESTION_FACTS_SHOW": "on"}
MODE = {"SUGGESTIONS_MODE": "unproven:w2:owner:2027-01-10"}
SHOWN = {**ON, **MODE}
KEYS_6_2 = ["mode", "first_day", "checked_at", "verdicts", "ideas", "results", "sealed", "tracks", "random_days", "agreement",
            "engines_tried"]
IDEA_KEYS = ["id", "market_id", "direction", "state", "entry_low", "entry_high", "invalidation", "targets", "published_at",
             "valid_until", "seen", "proof"]
NO_PRICES = [k for k in IDEA_KEYS if k not in ("entry_low", "entry_high", "targets")]
STATE = {"state": "passed", "looks": [], "paused": False, "next_look": None}


@pytest.fixture(scope="module")
def two_days():
    return two_day_records()


class Prices:
    def __init__(self, rows=None, failing=False):
        self.rows, self.failing, self.asked = rows or {}, failing, []

    def get(self, url, params, timeout):
        self.asked.append((params["pair"], params["interval"], timeout))
        if self.failing:
            raise requests.ConnectionError
        rows = [[t, *map(str, c[:4]), "0", str(c[4]), 1] for t, c in self.rows.items()]
        return SimpleNamespace(json=lambda: {"error": [], "result": {params["pair"]: rows, "last": 0}})


def analysts(records, env=MODE, now=LATER):
    return sd.ideas_doc(records, now, env)["analysts"]


def open_idea(records):
    return records[0]["markets"]["btc"]["idea"]


def hours_after(idea, now, spikes=()):
    level = idea["entry_high"]
    flat = (level, level * 1.0001, level * 0.9999, level, 1.0)
    out = dict.fromkeys(range(first_hour(idea["made"]), whole_hour(now), HOUR), flat)
    for number, price in spikes:
        t = first_hour(idea["made"]) + number * HOUR
        out[t] = (level, max(level, price), min(level, price), level, 1.0)
    return out


def with_outcome(records, market, **changes):
    first = json.loads(json.dumps(records[0]))
    first["markets"][market] |= changes
    return [first]


def outline(node):
    if isinstance(node, dict):
        return {k: outline(v) for k, v in node.items()}
    return [outline(v) for v in node[:1]] if isinstance(node, list) else type(node).__name__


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


def test_a_record_made_before_the_daily_closes_still_gives_a_document(two_days, monkeypatch):
    older = json.loads(json.dumps(two_days))
    for record in older:
        for market in record["markets"].values():
            market.pop("daily", None)
    doc = shown(older, monkeypatch, STATE)
    assert doc["markets"] and all("daily" not in market and market["frames"] for market in doc["markets"])


def test_the_sealed_sample_opens_and_has_the_shape_of_the_document(two_days, monkeypatch):
    kept = json.loads(sample.OUT.read_text(encoding="utf-8"))
    fresh, public = sample.made(), Ed25519PrivateKey.from_private_bytes(sample.SEED).public_key()
    assert kept["opaquePath"] == fresh["opaquePath"] and [v["name"] for v in kept["vectors"]] == ["recording", "passed", "unproven"]
    for vector, again in zip(kept["vectors"], fresh["vectors"]):
        docs = [gheymat_seal.open_envelope(json.loads(v["envelope"]), sample.KEY, public, sd.IDEAS, now=LATER) for v in (vector, again)]
        assert outline(docs[0]) == outline(docs[1])


def test_the_unproven_sample_holds_every_kind_of_row():
    kept = json.loads(sample.OUT.read_text(encoding="utf-8"))
    public = Ed25519PrivateKey.from_private_bytes(sample.SEED).public_key()
    envelope = next(json.loads(v["envelope"]) for v in kept["vectors"] if v["name"] == "unproven")
    doc = gheymat_seal.open_envelope(envelope, sample.KEY, public, sd.IDEAS, now=LATER)
    found = doc["analysts"]
    assert found["mode"] == "unproven" and doc["how_it_works"] == sd.HOW
    assert {v["market_id"]: v["state"] for v in found["verdicts"]} == {"btc": "idea", "eth": "idea", "sol": "disagree", "xrp": "idea"}
    assert {i["market_id"]: (i["direction"], i["state"] == "withdrawn", "targets" in i) for i in found["ideas"]} == {
        "btc": ("buy", False, True), "eth": ("buy", True, False), "xrp": ("sell", False, False)}
    assert {(r["market_id"], r["closed_by"]) for r in found["results"]} == {("eth", "stop"), ("sol", "target")}


@pytest.mark.parametrize("state", [None, STATE, {**STATE, "paused": True}])
def test_the_old_lists_stay_empty(two_days, monkeypatch, state):
    doc = shown(two_days, monkeypatch, state)
    assert doc["setups"] == doc["watching"] == doc["results"] == doc["never_entered"] == []
    assert doc["open_count"] == 1 and "confidence" not in doc["record"]["rules"]


def test_counts_and_comparisons_still_hold_the_results(two_days, monkeypatch):
    doc = shown(two_days, monkeypatch)
    everything, *rows = doc["result_stats"]
    assert everything["closed"] == 2 and everything["running"] == 1 and "market_id" not in everything
    assert everything["from"] <= everything["to"] and {r["market_id"] for r in rows} == set(sm.NAMES)
    assert {"return_percent", "worst_fall_percent", "holding_return_percent", "holding_worst_fall_percent"} <= set(rows[0])
    assert all(p["live"] is False for p in doc["past_tests"]) and len(doc["past_tests"]) == 8
    assert doc["compared_with"]["doing_nothing"]["total"] == 0 and doc["compared_with"]["random_entries"]["closed"] == 2


def test_a_withdrawn_idea_is_counted(two_days, monkeypatch):
    ident = two_days[0]["markets"]["btc"]["idea"]["id"]
    gone = shown([two_days[0], {**two_days[1], "withdrawn": [ident]}], monkeypatch)
    assert gone["withdrawn_count"] == 1 and gone["result_stats"][0]["made"] == 3


def test_the_markets_keep_their_charts(two_days, monkeypatch):
    doc = shown(two_days, monkeypatch)
    assert [m["id"] for m in doc["markets"]] == sorted(sm.NAMES)
    for market in doc["markets"]:
        assert [f["frame"] for f in market["frames"]] == ["1h", "4h", "1d"]
        for frame in market["frames"]:
            assert len({len(frame[k]) for k in ("t", *"ohlcv")}) == 1 and frame["t"] == sorted(frame["t"])
        daily, shown_days = market["daily"], market["frames"][2]
        assert len(daily["t"]) == len(daily["c"]) == 400 and daily["t"] == sorted(daily["t"])
        assert daily["t"][-60:] == shown_days["t"] and daily["c"][-60:] == shown_days["c"]


def test_the_biggest_move_of_an_old_day_still_has_its_news(two_days):
    old = json.loads(json.dumps(two_days[0]))
    for found in old["markets"].values():
        found["news"] = found.pop("move_news")
    assert sd.facts_doc([old], NOW + 200) == sd.facts_doc(two_days[:1], NOW + 200)


def test_a_record_without_an_asked_day_still_shows_the_markets(two_days):
    off = [{**body, "markets": {m: {**f, "outcome": "off"} for m, f in body["markets"].items()}, "baselines": []} for body in two_days]
    for records in (off, [{**two_days[0], "engine": "old"}]):
        doc = sd.documents(ON, records, LATER)[sd.IDEAS]
        assert [m["id"] for m in doc["markets"]] == sorted(sm.NAMES) and doc["open_count"] == 0
        assert doc["setups"] == [] and doc["how_it_works"] == sd.HOW_FREE
    doc = sd.documents(ON, off, LATER)[sd.IDEAS]
    assert doc["record"]["days"] == 2 and doc["record"]["first_day"] == sd.iso_day(off[0]["made"])
    assert all({"holding_return_percent", "holding_worst_fall_percent"} <= set(row) for row in doc["result_stats"][1:])


def test_every_text_has_both_languages(two_days):
    found = [*texts(sd.ideas_doc(two_days, LATER, MODE)), *texts(sd.facts_doc(two_days, LATER))]
    assert len(found) > 5 and all(t["en"] and t["fa"] for t in found)
    assert not any(sa.promises(f"{t['en']} {t['fa']}") for t in found)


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


def test_each_document_has_its_own_switch_and_is_off_by_default(two_days):
    assert sd.documents({}, two_days, LATER) == {}
    assert set(sd.documents({"SUGGESTION_FACTS_SHOW": "on"}, two_days, LATER)) == {sd.FACTS}
    assert set(sd.documents(ON, two_days, LATER)) == {sd.IDEAS, sd.FACTS}
    assert sd.documents(ON, [], LATER) == {}


@pytest.fixture
def stored(two_days, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GHEYMAT_STATE_KEY", ENV["GHEYMAT_STATE_KEY"])
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY", raising=False)
    monkeypatch.setattr(feed_publish, "PLAIN_ALSO", False)
    monkeypatch.setattr(feed_publish, "_DIST_ROOT", None)
    monkeypatch.setattr(feed_publish, "SEALER", gheymat_seal.Sealer(b"p" * 32, Ed25519PrivateKey.generate()))
    monkeypatch.setattr(sd, "time", sd.time)
    dr.STATE.mkdir()
    files, before = {}, None
    for body in two_days:
        raw = dr.sealed({**body, "previous": before}, KEYS)
        files[f"{body['day']}.bin"], before = raw, hashlib.sha256(raw).hexdigest()
    hub = Hub()
    hub.add(sh.ARTIFACT, NOW + DAY, files)
    return hub


def run_docs(hub, switches, now=LATER, http=None):
    lines, sd.time = [], SimpleNamespace(time=lambda: now)
    code = sd.main({**ENV, **switches}, lines.append, now, hub, http or Prices())
    gheymat_snapshot.invest_step(Path("dist"), ".feed-state")
    shown = {name: gheymat_seal.load_published(Path("dist"), name, feed_publish.SEALER) for name in sd.SWITCHES}
    return code, lines, {name: doc for name, doc in shown.items() if doc}


def test_documents_are_sealed_like_the_others(stored, two_days):
    code, lines, shown = run_docs(stored, ON)
    assert (code, lines) == (0, ["suggestion documents: 2 made"])
    assert shown == json.loads(json.dumps(sd.documents(ON, sh.loaded(stored, KEYS)[1], LATER)))
    raw = b"".join(path.read_bytes() for path in (*dr.STATE.iterdir(), *Path("dist/d").iterdir()))
    assert b"setups" not in raw and b"key_levels" not in raw and not Path("dist/v1").exists()


def test_a_document_is_made_once_a_day(stored):
    first = run_docs(stored, ON)[2]
    assert run_docs(Hub(), ON) == (0, ["suggestion documents: already made today"], first)
    assert run_docs(stored, ON, LATER + DAY)[1] == ["suggestion documents: 2 made"]


def test_a_switched_off_document_leaves_the_feed(stored):
    run_docs(stored, ON)
    assert set(run_docs(stored, {"SUGGESTION_FACTS_SHOW": "on"})[2]) == {sd.FACTS}
    assert run_docs(stored, {}) == (0, ["suggestion documents: off"], {})
    assert not list(dr.STATE.iterdir())


def test_a_broken_record_publishes_nothing_and_says_only_the_kind(stored):
    stored.add(sh.ARTIFACT, NOW + DAY + HOUR, {"2027-01-20.bin": b"broken"})
    assert run_docs(stored, ON) == (1, ["::warning::suggestion documents: not made (NotReady)"], {})


def test_an_old_copy_leaves_the_feed_when_no_new_one_can_be_made(stored):
    shown = run_docs(stored, ON)[2]
    stored.add(sh.ARTIFACT, NOW + DAY + HOUR, {"2027-01-20.bin": b"broken"})
    assert run_docs(stored, ON, LATER + DAY)[::2] == (1, shown)
    midnight = (LATER // DAY + 2) * DAY
    assert run_docs(stored, ON, midnight + 5 * HOUR)[::2] == (1, shown)
    assert run_docs(stored, ON, midnight + 7 * HOUR)[::2] == (1, {})


def test_an_old_copy_loses_its_verdicts_and_ideas_and_keeps_its_markets(stored):
    assert published(run_docs(stored, SHOWN)[2])["ideas"]
    stored.add(sh.ARTIFACT, NOW + DAY + HOUR, {"2027-01-20.bin": b"broken"})
    young = run_docs(stored, SHOWN, LATER + DAY)[2]
    assert published(young)["verdicts"] and published(young)["ideas"]
    code, _, shown = run_docs(stored, SHOWN, NOW + DAY + 90 + sd.FRESH_HOURS * HOUR + 60)
    assert code == 1 and published(shown)["verdicts"] == published(shown)["ideas"] == []
    assert shown[sd.IDEAS]["markets"] and published(shown)["results"]


def test_an_idea_past_its_time_leaves_a_stored_copy(two_days):
    doc = sd.ideas_doc(two_days, LATER, MODE)
    doc["analysts"]["ideas"][0]["valid_until"] = sh.stamp(LATER - 1)
    sd.expire(doc, LATER)
    assert doc["analysts"]["ideas"] == [] and doc["analysts"]["verdicts"]


def test_a_switched_off_document_leaves_even_when_the_record_is_broken(stored):
    assert len(run_docs(stored, ON)[2]) == 2
    stored.add(sh.ARTIFACT, NOW + DAY + HOUR, {"2027-01-20.bin": b"broken"})
    assert run_docs(stored, {"SUGGESTION_FACTS_SHOW": "on"})[::2] == (1, {})


def test_the_market_step_of_the_price_build_publishes_them(stored, monkeypatch):
    called = []
    monkeypatch.setattr(sd, "publish", lambda out, state_dir, *_: called.append((out, state_dir)))
    monkeypatch.setattr(gheymat_markets, "publish", lambda *_: 1 / 0)
    gheymat_snapshot.markets_step(Path("dist"), ".feed-state")
    assert called == [(Path("dist"), ".feed-state")]


def test_an_empty_record_publishes_nothing(stored):
    assert run_docs(Hub(), ON) == (0, ["suggestion documents: 0 made"], {})


def test_the_copy_is_made_without_a_restored_state_folder(stored):
    dr.STATE.rmdir()
    assert run_docs(stored, ON)[1] == ["suggestion documents: 2 made"]


def test_the_record_is_not_read_again_until_it_changes_or_an_hour_passes(stored, monkeypatch):
    run_docs(stored, ON, LATER + DAY)
    loaded, reads = sh.loaded, []
    monkeypatch.setattr(sh, "loaded", lambda *args: reads.append(1) or loaded(*args))
    assert run_docs(stored, ON, LATER + DAY + HOUR - 1)[1] == ["suggestion documents: nothing new"]
    assert not reads
    assert run_docs(stored, ON, LATER + DAY + HOUR)[1] == ["suggestion documents: 2 made"]
    stored.add(sh.ARTIFACT, NOW + DAY + HOUR, {"2027-01-20.bin": b"broken"})
    assert run_docs(stored, ON, LATER + DAY + HOUR + 1)[0] == 1


def test_a_new_approval_is_shown_without_waiting_an_hour(stored):
    run_docs(stored, ON, LATER + DAY)
    assert run_docs(stored, {**ON, **MODE}, LATER + DAY + 60)[1] == ["suggestion documents: 2 made"]
    assert run_docs(stored, {**ON, **MODE}, LATER + DAY + 120)[1] == ["suggestion documents: nothing new"]


def test_a_normal_price_build_writes_a_new_copy_only_once(stored, monkeypatch):
    monkeypatch.setattr(sd, "time", SimpleNamespace(time=lambda: LATER))
    sd.main({**ENV, **ON}, lambda _: None, LATER, stored)
    out = Path("dist")

    def build():
        gheymat_snapshot.suggestion_step(out, ".feed-state", feed_publish._reader(out))
        return {path.name: path.read_bytes() for path in (out / "d").iterdir()}

    first = build()
    assert len(first) == 2 and build() == first


def test_a_price_build_without_history_publishes_the_copy(monkeypatch, tmp_path):
    run_main(monkeypatch, tmp_path, both)
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / "state"))
    called = []
    monkeypatch.setattr(sd, "publish", lambda out, state_dir, *_: called.append(state_dir))
    assert gheymat_snapshot.main() == 0
    assert called == [str(tmp_path / "state")]


def test_a_broken_copy_never_stops_the_prices_and_is_replaced(stored, monkeypatch, capsys):
    (dr.STATE / sd.STORED).write_bytes(b"broken")
    gheymat_snapshot.invest_step(Path("dist"), ".feed-state")
    gheymat_snapshot.invest_step(Path("dist"), None)
    assert not Path("dist").exists()
    assert run_docs(stored, ON)[1] == ["suggestion documents: 2 made"]
    monkeypatch.setattr(sd, "publish", lambda *_: 1 / 0)
    gheymat_snapshot.invest_step(Path("dist"), ".feed-state")
    assert capsys.readouterr().out == "invest: skipped: ZeroDivisionError\n"


def test_the_stored_copy_is_never_sealed_with_the_key_the_apps_hold(stored):
    env = {"GHEYMAT_STATE_KEY": "", "GHEYMAT_PAYLOAD_KEY": base64.b64encode(b"p" * 32).decode()}
    assert run_docs(stored, {**ON, **env}) == (0, ["suggestion documents: off"], {})


def test_the_documents_belong_to_the_first_version_only():
    names = {name.removeprefix("v1/") for name in sd.SWITCHES}
    assert names <= set(verify_sealed.relative_logicals(["core"], {"usd"}))
    assert not names & set(verify_sealed.relative_logicals(["ai"], {"usd"}))


def test_the_step_runs_before_the_prices_and_cannot_fail_the_run():
    step = PUBLISH.split("- name: Invest documents\n")[1].split("- name: ")[0]
    assert "continue-on-error: true\n" in step and "run: timeout 12 python tools/suggestion_docs.py\n" in step
    assert "ANTHROPIC" not in step and "SIGNING" not in step and all(f"{name}: ${{{{ vars.{name} }}}}\n" in step for name in sd.SWITCHES.values())
    order = [PUBLISH.index(f"- name: {name}\n") for name in ("Restore feed state", "Invest documents", "Publish prices", "Save feed state")]
    assert order == sorted(order)


def test_a_text_that_looks_like_a_promise_is_found():
    assert sa.promises("A sure win") and not sa.promises("A calm day")


def test_the_analysts_key_has_the_agreed_shape(two_days):
    found = analysts(two_days[:1], now=NOW + 200)
    assert list(found) == KEYS_6_2
    assert (found["mode"], found["first_day"], found["checked_at"], found["engines_tried"]) == ("unproven", sd.iso_day(NOW + 90), None, 1)
    btc, xrp = (next(v for v in found["verdicts"] if v["market_id"] == m) for m in ("btc", "xrp"))
    assert list(btc) == ["market_id", "judged_at", "state", "chart", "news"]
    assert (btc["state"], btc["judged_at"], xrp["state"]) == ("idea", sh.stamp(NOW + 90), "quiet")
    assert list(btc["chart"]) == list(btc["news"]) == ["direction", "line", "reasons", "change"]
    assert list(btc["chart"]["reasons"][0]) == ["against", "text"]
    sources = btc["news"]["reasons"][0]["sources"]
    assert [list(s) for s in sources] == [["name", "url", "at", "state_media"]] * 2
    assert {s["name"] for s in sources} == {"Outlet One", "Outlet Two"} and sources[0]["url"].startswith("https://")
    assert xrp["chart"] == {"direction": "nothing", "line": card_text("The view for five days"), "reasons": [],
                            "change": card_text("A close below the zone")}
    assert "strength" not in json.dumps(found)


def test_neutral_and_weak_views_are_shown_and_one_outlet_stays_hidden():
    said = {"line": card_text("Nothing clear"), "change": card_text("A new fact"), "counts": False,
            "reasons": [{"inputs": ["h1"], "against": False, "text": card_text("Reports say little")}]}
    news = {"outlets": {"h1": "Outlet One"}, "links": {"h1": "https://one.example/a"}, "times": {"h1": NOW}, "state_media": []}
    neutral = sd.view_of({**said, "direction": "nothing"}, news)
    assert (neutral["direction"], neutral["line"], neutral["change"]) == ("nothing", said["line"], said["change"])
    assert neutral["reasons"] == [{"against": False, "text": card_text("Reports say little"),
                                   "sources": [{"name": "Outlet One", "url": "https://one.example/a", "at": sh.stamp(NOW),
                                                "state_media": False}]}]
    assert sd.view_of({**said, "direction": "up"}, news) == {**neutral, "direction": "up"}
    hidden = {"direction": "nothing", "line": None, "reasons": [], "change": None}
    assert sd.view_of({**said, "direction": "up", "why": "one outlet"}, news) == hidden


@pytest.mark.parametrize("chart, news, why, state", [
    ("up", "up", None, "idea"), ("down", "down", None, "idea"), ("up", "down", None, "disagree"), ("up", "nothing", None, "quiet"),
    ("nothing", "nothing", None, "quiet"), ("up", "up", "one outlet", "quiet")])
def test_two_weak_views_say_what_they_lean_to_without_an_idea(two_days, chart, news, why, state):
    found = two_days[0]["markets"]["xrp"]
    records = with_outcome(two_days, "xrp", outcome="quiet", chart={**found["chart"], "direction": chart, "counts": False},
                           news={**found["news"], "direction": news, "counts": False, **({"why": why} if why else {})})
    shown = analysts(records, now=NOW + 200)
    row = next(v for v in shown["verdicts"] if v["market_id"] == "xrp")
    assert row["state"] == state and row["chart"]["direction"] == chart
    assert "xrp" not in {idea["market_id"] for idea in shown["ideas"]}


def weak_pair(records, market, direction):
    found = records[-1]["markets"][market]
    found |= {"outcome": "quiet", **{name: {**found[name], "direction": direction, "counts": False} for name in ("chart", "news")}}
    return records


@pytest.mark.parametrize("direction, state", [("up", "idea"), ("down", "quiet")])
def test_two_weak_views_against_an_open_idea_are_no_new_idea(two_days, direction, state):
    records = weak_pair(later_day(two_days[:1]), "btc", direction)
    assert "btc" in {idea["market_id"] for idea in analysts(records, now=records[-1]["made"] + HOUR)["ideas"]}
    assert told(records, "btc")["state"] == state


def test_an_older_weak_pair_is_shown_with_its_day_and_not_as_an_idea(two_days):
    records = weak_pair(later_day(two_days), "xrp", "up")
    assert told(records, "xrp")["state"] == "idea"
    row = told(later_day(records, xrp="failed"), "xrp")
    assert (row["state"], row["chart"]["direction"], row["judged_at"]) == ("quiet", "up", sh.stamp(records[-1]["made"]))


def test_weak_views_of_an_older_engine_stay_hidden(two_days, monkeypatch):
    records = weak_pair(later_day(two_days), "xrp", "up")
    monkeypatch.setattr(sd, "ENGINE", "another")
    row = told(records, "xrp")
    assert (row["state"], row["chart"]["direction"], row["news"]["direction"]) == ("quiet", "nothing", "nothing")


def test_an_open_buy_idea_has_its_prices_and_proof(two_days):
    sealed = open_idea(two_days)
    found = next(i for i in analysts(two_days)["ideas"] if i["market_id"] == "btc")
    assert list(found) == IDEA_KEYS and found["proof"] == {"hash": sealed["hash"], "salt": sealed["salt"]}
    assert (found["direction"], found["state"], found["invalidation"], found["targets"], found["seen"]) == (
        "buy", "running", sealed["stop"], sealed["targets"], None)
    assert (found["published_at"], found["valid_until"]) == (sh.stamp(sealed["made"]), sh.stamp(sealed["until"]))


def test_an_open_sell_idea_carries_no_entry_and_no_target(two_days):
    sealed = open_idea(two_days)
    sell = {**sealed, **sh.levels("btc", "sell", sealed["price"], sealed["price"] * 0.03, sealed["made"])}
    records = with_outcome(two_days, "btc", idea=sell)
    found = next(i for i in analysts(records, now=NOW + 200)["ideas"] if i["market_id"] == "btc")
    assert list(found) == NO_PRICES and found["direction"] == "sell" and found["invalidation"] == sell["stop"]
    assert found["proof"] == {"hash": sealed["hash"]}


def test_closed_ideas_of_every_engine_are_listed_with_their_engine(two_days):
    old = [{**two_days[0], "engine": "old"}, two_days[1]]
    for records, engine in ((two_days, sa.ENGINE), (old, "old")):
        results = analysts(records)["results"]
        assert [list(r) for r in results] == [["id", "market_id", "engine_version", "model", "closed_at", "closed_by",
                                               "result_in_risk", "change_percent", "won", "withdrawn", "proof"]] * 2
        assert {(r["market_id"], r["closed_by"], r["won"]) for r in results} == {("eth", "stop", False), ("sol", "target", True)}
        assert {r["engine_version"] for r in results} == {engine} and {r["model"] for r in results} == {sa.MODEL}
        assert analysts(records)["first_day"] == sd.iso_day(records[0]["made"])
        assert [r["closed_at"] for r in results] == sorted(r["closed_at"] for r in results)


@pytest.mark.parametrize("mode", [None, "", "on", "gate", "unproven:w1:owner:2027-01-10", "unproven:w2", "unproven:w2:owner",
                                  "unproven:w2:owner:", "unproven:w2:2027-01-10", "unproven:w2:other:2027-01-10",
                                  "unproven:w2:owner:2027-13-01", "unproven:w2:owner:2027-01-10 ",
                                  "unproven:w2:owner:2099-01-01", "unproven:w2:owner:2027-01-18"])
def test_without_approval_nothing_is_shown_but_the_rest_is_sent(two_days, mode):
    env = {} if mode is None else {"SUGGESTIONS_MODE": mode}
    for state in (None, STATE):
        records = [*two_days[:-1], {**two_days[-1], "gate": state or two_days[-1]["gate"]}]
        doc = sd.ideas_doc(records, LATER, env)
        found = doc["analysts"]
        assert found["mode"] != "unproven" and found["verdicts"] == found["ideas"] == found["results"] == []
        assert doc["how_it_works"] == sd.HOW_FREE
        assert len(found["sealed"]) == 3 and len(found["tracks"]) == 3 and len(doc["markets"]) == 4


@pytest.mark.parametrize("reason", ["owner", "legal"])
def test_the_approval_names_its_reason_and_counts_from_its_own_day(two_days, reason):
    today = {"SUGGESTIONS_MODE": f"unproven:w2:{reason}:{sd.iso_day(LATER)}"}
    assert analysts(two_days, today)["ideas"] and not sd.approved(today, LATER - DAY)


def test_the_sealed_list_holds_the_time_and_lock_of_every_idea(two_days):
    ideas = sh.ideas_of(two_days)
    for env in (MODE, {}):
        assert analysts(two_days, env)["sealed"] == [{"at": sh.stamp(i["made"]), "hash": i["hash"]} for i in ideas]


def test_a_closed_idea_publishes_what_its_hash_was_made_from(two_days):
    hashes = {idea["hash"] for idea in sh.ideas_of(two_days)}
    for row in json.loads(json.dumps(analysts(two_days)))["results"]:
        proof = row["proof"]
        assert proof["hash"] in hashes and proof["hash"] == sa.digest({k: v for k, v in proof.items() if k != "hash"})


def test_one_loss_does_not_hide_unproven_ideas(two_days):
    records = [*two_days[:-1], {**two_days[-1], "gate": {**two_days[-1]["gate"], "paused": True}}]
    assert analysts(records)["ideas"] and analysts(records)["verdicts"]


def test_an_old_record_shows_no_idea_and_no_verdict(two_days):
    found = analysts(two_days, now=LATER + 2 * DAY)
    assert found["verdicts"] == found["ideas"] == [] and len(found["results"]) == 2


@pytest.mark.parametrize("where", ["variable", "record"])
def test_a_withdrawn_idea_keeps_no_price(two_days, where):
    ids = [open_idea(two_days)["id"], two_days[0]["markets"]["eth"]["idea"]["id"]]
    records = two_days if where == "variable" else [two_days[0], {**two_days[1], "withdrawn": ids}]
    env = {**MODE, "SUGGESTIONS_WITHDRAWN": ", ".join(ids)} if where == "variable" else MODE
    found = analysts(records, env)
    idea = next(i for i in found["ideas"] if i["market_id"] == "btc")
    assert list(idea) == NO_PRICES and idea["state"] == "withdrawn" and list(idea["proof"]) == ["hash"]
    assert {r["market_id"]: r["withdrawn"] for r in found["results"]} == {"eth": True, "sol": False}
    assert {r["market_id"]: list(r["proof"]) for r in found["results"]} == {"eth": ["hash"], "sol": ["hash", *sr.PROOF]}
    verdict = analysts(records[:1] if where == "variable" else [{**records[0], "withdrawn": ids}], env, NOW + 200)["verdicts"]
    assert next(v for v in verdict if v["market_id"] == "btc")["state"] == "idea"


@pytest.mark.parametrize("direction, state", [("up", "idea"), ("down", "quiet")])
def test_an_open_idea_is_not_shown_beside_two_views_against_it(two_days, direction, state):
    market = two_days[0]["markets"]["btc"]
    again = {**market, "outcome": "still_open", "chart": {**market["chart"], "direction": direction},
             "news": {**market["news"], "direction": direction}}
    del again["idea"]
    records = [two_days[0], {**two_days[1], "markets": {**two_days[1]["markets"], "btc": again}}]
    found = analysts(records)
    assert next(v for v in found["verdicts"] if v["market_id"] == "btc")["state"] == state
    assert any(i["market_id"] == "btc" for i in found["ideas"])


@pytest.mark.parametrize("outcome, state", [("still_open", "idea"), ("disagree", "disagree"), ("no_room", "quiet"),
                                            ("failed", "failed"), ("no_data", "failed"), ("source problem", "failed"),
                                            ("cap", "failed"), ("off", "failed"), ("no time", "failed")])
def test_each_outcome_is_one_of_four_states(two_days, outcome, state):
    records = with_outcome(two_days, "xrp", outcome=outcome)
    found = next(v for v in analysts(records, now=NOW + 200)["verdicts"] if v["market_id"] == "xrp")
    assert found["state"] == state


def test_an_unasked_or_failed_view_is_left_out(two_days):
    records = with_outcome(two_days, "xrp", outcome="failed", chart={"failed": "shape"})
    del records[0]["markets"]["btc"]["chart"], records[0]["markets"]["btc"]["news"]
    records[0]["markets"]["btc"]["outcome"] = "cap"
    found = {v["market_id"]: v for v in analysts(records, now=NOW + 200)["verdicts"]}
    assert found["xrp"]["chart"] is None and found["xrp"]["news"]
    assert found["btc"]["chart"] is found["btc"]["news"] is None


def test_the_tracks_count_every_view_and_only_valid_days(two_days):
    rows = {row["id"]: row for row in analysts(two_days)["tracks"]}
    assert list(rows) == ["chart", "news", "both"]
    assert list(rows["both"]) == ["id", "entries", "closed", "mean", "total", "won", "target", "stop", "expired", "unknown", "up",
                                  "from", "to"]
    assert [(r["entries"], r["closed"], r["won"], r["target"], r["stop"], r["up"]) for r in rows.values()] == [(3, 2, 1, 1, 1, 3)] * 3
    broken = with_outcome(two_days, "btc", news={"failed": "shape"})
    assert [row["entries"] for row in analysts(broken, now=NOW + 200)["tracks"]] == [2, 2, 2]
    apart = with_outcome(two_days, "btc", news={**two_days[0]["markets"]["btc"]["news"], "direction": "down"})
    assert [(row["entries"], row["up"]) for row in analysts(apart, now=NOW + 200)["tracks"]] == [(3, 3), (3, 2), (2, 2)]


def test_random_days_stand_beside_the_closed_ideas(two_days):
    doc = sd.ideas_doc(two_days, LATER, MODE)
    found = doc["analysts"]["random_days"]
    assert found == {"closed": 0, "mean": None, "won_percent": None}
    assert doc["compared_with"]["random_entries"]["closed"] == 2


def test_only_ideas_with_a_random_day_are_compared(two_days, monkeypatch):
    days = iter([(0.2, 0.5), sd.NO_RANDOM_DAY])
    monkeypatch.setattr(sd, "random_result", lambda *_: next(days))
    assert analysts(two_days)["random_days"] == {"closed": 1, "mean": 0.2, "won_percent": 50.0}


def test_the_agreement_figures(two_days):
    found = analysts(two_days[:1], now=NOW + 200)["agreement"]
    assert list(found) == ["days", "same", "expected_by_chance", "both_wrong", "follows_last_day", "follows_last_5_days", "failed"]
    assert (found["days"], found["same"], found["expected_by_chance"], found["both_wrong"]) == (4, 3, 2.25, 0)
    assert found["failed"] == {"chart": 0, "news": 0}
    market = two_days[0]["markets"]["btc"]
    frames = market["input"]["candles"]
    day, five = (frames["1h"][-1][3] > frames["1h"][-25][3], frames["1d"][-1][3] > frames["1d"][-6][3])
    only = with_outcome(two_days, "btc")
    only[0]["markets"] = {"btc": market}
    one = analysts(only, now=NOW + 200)["agreement"]
    assert one["follows_last_day"] == {"chart": float(day), "news": float(day)}
    assert one["follows_last_5_days"] == {"chart": float(five), "news": float(five)}
    later = [only[0], {**two_days[1], "as_of": whole_hour(NOW) + 6 * DAY, "markets": {},
                       "candles": {"btc": {str(whole_hour(NOW + 90) + 119 * HOUR): [1.0, 1.0, 1.0, 1.0, 1.0]}}}]
    assert analysts(later)["agreement"]["both_wrong"] == 1
    empty = analysts([{**two_days[0], "markets": {}}], now=NOW + 200)["agreement"]
    assert empty["days"] == 0 and empty["follows_last_day"] == {"chart": None, "news": None}


def test_a_stopped_method_is_said(two_days):
    records = with_outcome(two_days, "btc", outcome="off", why="checkpoint")
    doc = sd.ideas_doc([two_days[0], *records], LATER, MODE)
    assert doc["how_it_works"][0] == sd.STOPPED and doc["how_it_works"][1:] == sd.HOW
    assert not sa.promises(" ".join(f"{t['en']} {t['fa']}" for t in [sd.STOPPED, *sd.HOW]))


def test_the_markets_stay_with_an_empty_analysts_record(two_days):
    off = [{**body, "markets": {m: {**f, "outcome": "off"} for m, f in body["markets"].items()}, "baselines": []} for body in two_days]
    doc = sd.ideas_doc(off, LATER, MODE)
    found = doc["analysts"]
    assert found["first_day"] is None and found["verdicts"] == found["ideas"] == found["results"] == found["sealed"] == []
    assert found["engines_tried"] == 0 and [m["id"] for m in doc["markets"]] == sorted(sm.NAMES)


def published(shown):
    return shown[sd.IDEAS]["analysts"]


def btc_of(shown):
    return next(i for i in published(shown)["ideas"] if i["market_id"] == "btc")


def test_a_stop_hit_is_marked_at_the_next_hourly_check_and_stays(stored, two_days):
    idea, record = open_idea(two_days), sh.loaded(stored, KEYS)[1]
    calm = Prices(hours_after(idea, LATER))
    shown = run_docs(stored, SHOWN, http=calm)[2]
    assert btc_of(shown)["seen"] is None and published(shown)["checked_at"] == sh.stamp(whole_hour(LATER))
    assert calm.asked == [("XBTUSD", 60, 3)]
    again = Prices()
    run_docs(stored, SHOWN, LATER + 60, again)
    assert again.asked == []
    hit = Prices(hours_after(idea, LATER + HOUR, [(5, idea["stop"] * 0.99)]))
    shown = run_docs(Hub(), SHOWN, LATER + HOUR, hit)[2]
    mark = {"what": "stop", "at": sh.stamp(first_hour(idea["made"]) + 6 * HOUR)}
    assert btc_of(shown)["seen"] == mark and btc_of(shown)["state"] == "running"
    shown = run_docs(Hub(), SHOWN, LATER + 2 * HOUR, Prices(failing=True))[2]
    assert btc_of(shown)["seen"] == mark and published(shown)["checked_at"] == sh.stamp(whole_hour(LATER + HOUR))
    midnight = (LATER // DAY + 1) * DAY
    code, lines, shown = run_docs(stored, SHOWN, midnight + 60, Prices(failing=True))
    assert lines == ["suggestion documents: 2 made"] and btc_of(shown)["seen"] == mark
    assert sh.loaded(stored, KEYS)[1] == record


@pytest.mark.parametrize("level, what", [(("targets", 1.01), "target"), (("stop", 0.99), "stop")])
def test_a_level_reached_before_the_entry_is_marked(stored, two_days, level, what):
    idea = open_idea(two_days)
    name, factor = level
    price = (idea[name][0] if name == "targets" else idea[name]) * factor
    away = idea["entry_high"] * 1.02
    rows = dict.fromkeys(hours_after(idea, LATER), (away, away * 1.0001, away * 0.9999, away, 1.0))
    rows[first_hour(idea["made"])] = (away, max(away, price), min(away, price), away, 1.0)
    shown = run_docs(stored, SHOWN, http=Prices(rows))[2]
    assert btc_of(shown)["seen"]["what"] == what


def test_a_check_without_the_newest_hour_keeps_the_old_time(stored, two_days):
    rows = hours_after(open_idea(two_days), LATER - HOUR)
    shown = run_docs(stored, SHOWN, http=Prices(rows))[2]
    assert published(shown)["checked_at"] is None and btc_of(shown)["seen"] is None


def test_a_withdrawal_shows_at_the_next_run_without_the_record(stored, two_days):
    ident = open_idea(two_days)["id"]
    assert btc_of(run_docs(stored, SHOWN)[2])["state"] == "running"
    shown = run_docs(Hub(), {**SHOWN, "SUGGESTIONS_WITHDRAWN": ident}, LATER + 60)[2]
    assert btc_of(shown)["state"] == "withdrawn" and "targets" not in btc_of(shown)


@pytest.mark.parametrize("broken", [False, True])
def test_an_approval_taken_back_hides_the_ideas_at_once(stored, broken):
    assert published(run_docs(stored, SHOWN)[2])["ideas"]
    if broken:
        stored.add(sh.ARTIFACT, NOW + DAY + HOUR, {"2027-01-20.bin": b"broken"})
    code, _, shown = run_docs(stored, ON, LATER + 60)
    assert shown[sd.IDEAS]["how_it_works"] == sd.HOW_FREE
    found = published(shown)
    assert code == int(broken) and found["mode"] != "unproven" and found["ideas"] == found["verdicts"] == found["results"] == []
    assert shown[sd.IDEAS]["markets"]


def test_an_approval_given_shows_the_ideas_the_same_day(stored):
    assert published(run_docs(stored, ON)[2])["ideas"] == []
    _, lines, shown = run_docs(stored, SHOWN, LATER + 60)
    assert lines == ["suggestion documents: 2 made"] and published(shown)["ideas"]


def test_an_approval_given_again_after_a_failed_rebuild_shows_the_ideas(stored, monkeypatch):
    run_docs(stored, SHOWN)
    with monkeypatch.context() as broken:
        broken.setattr(sh, "loaded", lambda *_: 1 / 0)
        assert run_docs(stored, ON, LATER + 60)[0] == 1
    assert published(run_docs(stored, SHOWN, LATER + 120)[2])["ideas"]


def test_the_checked_time_waits_for_an_idea_too_new_to_check(two_days):
    old = open_idea(two_days)
    new = {**old, "id": "new", "made": LATER}
    for ideas, checked in (([old], sh.stamp(whole_hour(LATER))), ([old, new], None)):
        found = {"ideas": [{"id": i["id"], "seen": None} for i in ideas], "checked_at": None}
        sd.check({"documents": {sd.IDEAS: {"analysts": found}}, "open": ideas}, Prices(hours_after(old, LATER)), LATER)
        assert found["checked_at"] == checked


def test_a_copy_from_before_this_version_still_publishes(stored, two_days):
    old = {"day": two_days[-1]["day"], "wanted": sorted(ON), "documents": {sd.IDEAS: {"markets": [1]}}}
    (dr.STATE / sd.STORED).write_bytes(dr.sealed(old, KEYS))
    gheymat_snapshot.invest_step(Path("dist"), ".feed-state")
    assert gheymat_seal.load_published(Path("dist"), sd.IDEAS, feed_publish.SEALER) == {"markets": [1]}
    assert run_docs(stored, SHOWN, LATER + 60)[1] == ["suggestion documents: 2 made"]


def test_a_failing_check_only_warns(stored, monkeypatch):
    monkeypatch.setattr(sd, "check", lambda *_: 1 / 0)
    assert run_docs(stored, SHOWN)[:2] == (0, ["suggestion documents: 2 made",
                                              "::warning::suggestion documents: open ideas not checked"])


@pytest.mark.parametrize("change", ["mode", "withdrawn", "hit"])
def test_a_rebuild_that_is_killed_still_leaves_the_change_stored(stored, two_days, monkeypatch, change):
    idea = open_idea(two_days)
    run_docs(stored, SHOWN)
    switches = {"mode": ON, "withdrawn": {**SHOWN, "SUGGESTIONS_WITHDRAWN": idea["id"]}, "hit": SHOWN}[change]
    prices = Prices(hours_after(idea, LATER + DAY, [(5, idea["stop"] * 0.99)]))

    def killed(*_):
        raise SystemExit

    monkeypatch.setattr(sh, "loaded", killed)
    with pytest.raises(SystemExit):
        run_docs(stored, switches, LATER + DAY, prices)
    found = sd.held(dr.STATE, KEYS)["documents"][sd.IDEAS]["analysts"]
    if change == "mode":
        assert found["ideas"] == found["verdicts"] == found["results"] == []
    else:
        btc = next(i for i in found["ideas"] if i["market_id"] == "btc")
        assert btc["state"] == "withdrawn" if change == "withdrawn" else btc["seen"]["what"] == "stop"


def test_a_withdrawal_is_stored_before_any_price_is_asked(stored, two_days):
    ident = open_idea(two_days)["id"]
    run_docs(stored, SHOWN)
    seen = []

    class Looking(Prices):
        def get(self, url, params, timeout):
            seen.append(sd.held(dr.STATE, KEYS)["documents"][sd.IDEAS]["analysts"]["ideas"])
            return super().get(url, params, timeout)

    run_docs(Hub(), {**SHOWN, "SUGGESTIONS_WITHDRAWN": ident}, LATER + HOUR, Looking())
    assert [i["state"] for i in seen[0] if i["id"] == ident] == ["withdrawn"]


def test_a_price_source_that_hangs_cannot_hold_the_step(stored, monkeypatch):
    release = Event()
    monkeypatch.setattr(sd, "CHECK_LIMIT", 0.05)

    class Hanging(Prices):
        def get(self, url, params, timeout):
            release.wait(5)
            raise requests.ConnectionError

    started = monotonic()
    code, _, shown = run_docs(stored, SHOWN, http=Hanging())
    release.set()
    assert code == 0 and monotonic() - started < 4 and published(shown)["checked_at"] is None


def test_prices_are_asked_once_an_hour_also_while_the_record_is_a_day_old(stored, two_days):
    first, again = Prices(hours_after(open_idea(two_days), LATER + DAY)), Prices()
    assert run_docs(stored, SHOWN, LATER + DAY, first)[1] == ["suggestion documents: 2 made"]
    _, lines, shown = run_docs(stored, SHOWN, LATER + DAY + 60, again)
    assert lines == ["suggestion documents: nothing new"] and first.asked and again.asked == []
    assert published(shown)["checked_at"] == sh.stamp(whole_hour(LATER + DAY))


def test_the_step_gets_the_mode_and_the_withdrawals():
    step = PUBLISH.split("- name: Invest documents\n")[1].split("- name: ")[0]
    assert "SUGGESTIONS_MODE: ${{ vars.SUGGESTIONS_MODE }}\n" in step
    assert "SUGGESTIONS_WITHDRAWN: ${{ secrets.SUGGESTIONS_WITHDRAWN }}\n" in step


def later_day(records, **outcomes):
    last = json.loads(json.dumps(records[-1]))
    last |= {"day": sh.day_of(last["made"] + DAY), "made": last["made"] + DAY, "as_of": last["as_of"] + DAY, "settled": {}}
    for market, found in last["markets"].items():
        found.pop("idea", None)
        found["outcome"] = outcomes.get(market, "quiet")
    return [*records, last]


def told(records, market, now=None):
    now = now or records[-1]["made"] + HOUR
    return next(row for row in analysts(records, now=now)["verdicts"] if row["market_id"] == market)


@pytest.mark.parametrize("outcome", ["failed", "source problem", "cap", "no time"])
def test_a_coin_without_an_answer_today_shows_its_last_one_with_its_own_day(two_days, outcome):
    records = later_day(later_day(two_days), xrp=outcome)
    row = told(records, "xrp")
    assert row["state"] == "quiet" and row["chart"] and row["judged_at"] == sh.stamp(records[-2]["made"])
    assert told(records, "btc")["judged_at"] == sh.stamp(records[-1]["made"])


def test_an_answer_older_than_three_days_is_not_shown(two_days):
    records = later_day(two_days)
    for _ in range(2):
        records = later_day(records, xrp="failed")
    assert told(records, "xrp")["judged_at"] == sh.stamp(records[-3]["made"])
    records = later_day(records, xrp="failed")
    row = told(records, "xrp")
    assert row["state"] == "failed" and row["judged_at"] == sh.stamp(records[-1]["made"])


def test_an_older_idea_is_shown_again_only_while_it_is_open(two_days):
    records = later_day(two_days[:1], btc="failed", eth="failed")
    now = records[-1]["made"] + HOUR
    assert two_days[0]["markets"]["btc"]["outcome"] == two_days[0]["markets"]["eth"]["outcome"] == "idea"
    assert sd.last_answer(records, "btc", now, {"btc"}) is records[0]
    assert sd.last_answer(records, "eth", now, {"btc"}) is records[1]


@pytest.mark.parametrize("where", ["variable", "record"])
def test_a_withdrawn_idea_does_not_come_back_as_the_last_answer(two_days, where):
    records = later_day(two_days[:1], btc="failed")
    ident = two_days[0]["markets"]["btc"]["idea"]["id"]
    if where == "record":
        records[-1]["withdrawn"] = [ident]
    env = {**MODE, "SUGGESTIONS_WITHDRAWN": ident} if where == "variable" else MODE
    now = records[-1]["made"] + HOUR
    assert told(records, "btc", now)["state"] == ("idea" if where == "variable" else "failed")
    assert next(row for row in analysts(records, env, now)["verdicts"] if row["market_id"] == "btc")["state"] == "failed"


def test_a_stopped_method_shows_no_older_answer(two_days):
    records = later_day(later_day(two_days), xrp="off", btc="failed")
    records[-1]["markets"]["xrp"]["why"] = "checkpoint"
    assert told(records, "xrp")["state"] == told(records, "btc")["state"] == "failed"


def test_a_new_engine_keeps_the_answers_of_the_day(two_days, monkeypatch):
    before = analysts(two_days)["verdicts"]
    monkeypatch.setattr(sd, "ENGINE", "another")
    assert before and analysts(two_days)["verdicts"] == before
    assert sd.ideas_doc(two_days, LATER, MODE)["how_it_works"] == sd.HOW


def test_a_new_layout_makes_the_document_again_the_same_day(stored, monkeypatch):
    run_docs(stored, ON)
    assert run_docs(stored, ON)[1] == ["suggestion documents: already made today"]
    monkeypatch.setattr(sd, "LAYOUT", sd.LAYOUT + 1)
    assert run_docs(stored, ON)[1] == ["suggestion documents: 2 made"]
