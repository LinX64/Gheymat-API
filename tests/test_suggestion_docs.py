import base64
import hashlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from suggestion_samples import ENV, LATER, NOW, Hub, two_day_records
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
import verify_sealed
from suggestion_score import DAY, HOUR, RULES

KEYS = headline_log.state_keys({"GHEYMAT_STATE_KEY": ENV["GHEYMAT_STATE_KEY"]}, sh.INFO)
PUBLISH = (Path(__file__).resolve().parents[1] / ".github/workflows/gheymat-latest.yml").read_text()
ON = {"SUGGESTIONS_SHOW": "on", "SUGGESTION_FACTS_SHOW": "on"}
STATE = {"state": "passed", "looks": [], "paused": False, "next_look": None}


@pytest.fixture(scope="module")
def two_days():
    return two_day_records()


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
        daily, shown_days = market["daily"], market["frames"][2]
        assert len(daily["t"]) == len(daily["c"]) == 400 and daily["t"] == sorted(daily["t"])
        assert daily["t"][-60:] == shown_days["t"] and daily["c"][-60:] == shown_days["c"]


def test_a_record_made_before_the_daily_closes_still_gives_a_document(two_days, monkeypatch):
    older = json.loads(json.dumps(two_days))
    for record in older:
        for market in record["markets"].values():
            market.pop("daily", None)
    doc = shown(older, monkeypatch, STATE)
    assert doc["markets"] and all("daily" not in market and market["frames"] for market in doc["markets"])


def test_the_record_carries_the_rules_of_confidence(two_days, monkeypatch):
    rules = shown(two_days, monkeypatch)["record"]["rules"]["confidence"]
    assert rules == {"medium": {"closed": 100, "above": 0.0}, "high": {"closed": 200, "above": 0.15}}


def test_the_sealed_sample_opens_and_has_the_shape_of_the_document(two_days, monkeypatch):
    kept = json.loads(sample.OUT.read_text(encoding="utf-8"))
    fresh, public = sample.made(), Ed25519PrivateKey.from_private_bytes(sample.SEED).public_key()
    assert kept["opaquePath"] == fresh["opaquePath"] and [v["name"] for v in kept["vectors"]] == ["recording", "passed"]
    for vector, again in zip(kept["vectors"], fresh["vectors"]):
        docs = [gheymat_seal.open_envelope(json.loads(v["envelope"]), sample.KEY, public, sd.IDEAS, now=LATER) for v in (vector, again)]
        assert outline(docs[0]) == outline(docs[1])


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


def run_docs(hub, switches, now=LATER):
    lines, sd.time = [], SimpleNamespace(time=lambda: now)
    code = sd.main({**ENV, **switches}, lines.append, now, hub)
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
