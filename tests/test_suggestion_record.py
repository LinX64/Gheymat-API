import base64
import hashlib
import io
import zipfile

import pytest
import requests
from suggestion_samples import NOW, Model, found_at, reply_for, ticking

import day_record as dr
import headline_log
import suggestion_ask as sa
import suggestion_facts as sf
import suggestion_history as sh
import suggestion_market as sm
import suggestion_record as sr
from suggestion_score import DAY, HOUR, end_of, whole_hour

ENV = {"GHEYMAT_STATE_KEY": base64.b64encode(b"s" * 32).decode(), "ANTHROPIC_API_KEY": "key", "GITHUB_REPOSITORY": "a/b", "GH_TOKEN": "t"}
KEYS = headline_log.state_keys({"GHEYMAT_STATE_KEY": ENV["GHEYMAT_STATE_KEY"]}, sh.INFO)
OWN = {"head_repository_id": 1, "repository_id": 1, "head_branch": "master"}


def packed(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for day, raw in files.items():
            archive.writestr(f"{day}.bin", raw)
    return buffer.getvalue()


class Response:
    def __init__(self, content=b"", items=()):
        self.content, self.items = content, items

    def json(self):
        return {"artifacts": list(self.items)}


class Hub:
    def __init__(self):
        self.items, self.copies = {sh.ARTIFACT: [], sh.CLAIM: []}, {}

    def add(self, name, moment, files=None, expired=False, **run):
        ident = f"https://{len(self.copies)}"
        self.copies[ident] = packed(files or {})
        self.items[name].append({"id": ident, "expired": expired, "created_at": sh.stamp(moment), "workflow_run": {**OWN, **run},
                                 "archive_download_url": ident})

    def get(self, path, name=None, per_page=None):
        return Response(items=self.items[name]) if name else Response(self.copies[path])


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dr, "pause", lambda _: None)
    monkeypatch.setattr(sf, "CHECK_DAYS", 20)
    monkeypatch.setattr(sm, "SOURCES", {m: lambda s, code, now: found_at(now, seed=ord(code[0])) for m in sm.SOURCES})


def run_day(hub, model, now=NOW, env=ENV, claim=True, check=False):
    lines = []
    if claim:
        hub.add(sh.CLAIM, now)
    clock = (lambda: now) if check else ticking(now)
    assert sr.record(env, lines.append, clock, hub, model, check) == 0
    if not check:
        files = {p.stem: p.read_bytes() for p in sh.OUT.glob("*.bin")}
        hub.add(sh.ARTIFACT, now, files)
    return lines


def bodies(hub):
    return sh.loaded(hub, KEYS)[1]


def buy(market, now=NOW, **changes):
    return reply_for(sf.build(found_at(now, seed=ord(market[0]))), **changes)


def test_a_day_keeps_every_answer_before_its_result():
    hub, model = Hub(), Model({"btc": buy("btc"), "eth": requests.Timeout(), "sol": buy("sol", valid_hours=1)})
    lines = run_day(hub, model)
    body = bodies(hub)[0]
    assert {m: f["outcome"] for m, f in body["markets"].items()} == {"btc": "idea", "eth": "no answer", "sol": "dropped", "xrp": "none"}
    assert sorted(model.asked) == ["btc", "eth", "sol", "xrp"]
    assert body["cost"] == pytest.approx(3 * 0.136 + sa.WORST_USD) and body["previous"] is None and body["looks"] == []
    assert body["made"] == NOW + 90 and body["engine"] == sa.ENGINE
    assert set(body["candles"]) == set(sm.SOURCES) and len(body["candles"]["btc"]) == sh.FIRST_HOURS
    found = body["markets"]["btc"]
    assert found["input_hash"] == sa.digest(found["input"]) and found["reply"]["direction"] == "buy"
    assert {n: len(t) for n, t in found["times"].items()} == sa.SHOWN
    assert not any(word in " ".join(lines) for word in ("btc", "buy", "none", "idea"))
    assert hashlib.sha256((sh.OUT / f"{body['day']}.bin").read_bytes()).hexdigest() in lines[-1]


def test_the_hash_of_an_idea_covers_its_levels():
    hub = Hub()
    run_day(hub, Model({"btc": buy("btc")}))
    idea = bodies(hub)[0]["markets"]["btc"]["idea"]
    assert idea["hash"] == sa.digest({k: idea[k] for k in sr.PROOF}) and idea["id"] == idea["hash"][:16]
    assert idea["hash"] != sa.digest({**{k: idea[k] for k in sr.PROOF}, "stop": 1})


def test_a_market_with_an_open_idea_is_not_asked_again_and_days_are_chained(monkeypatch):
    hub = Hub()
    run_day(hub, Model({"btc": buy("btc")}))
    first = found_at(NOW, seed=ord("b"))
    still = {t: (*[first["hours"][max(first["hours"])][3]] * 4, 1.0) for t in range(whole_hour(NOW), whole_hour(NOW) + DAY, HOUR)}

    def source(session, code, now):
        hours = {**first["hours"], **still}
        return {"hours": hours, "days": found_at(now, seed=ord("b"))["days"], "second": hours}

    monkeypatch.setitem(sm.SOURCES, "btc", source)
    model = Model({})
    run_day(hub, model, NOW + DAY)
    one, two = bodies(hub)
    assert two["markets"]["btc"]["outcome"] == "open" and "btc" not in model.asked and len(model.asked) == 3
    assert two["previous"] == hashlib.sha256((sh.OUT / f"{one['day']}.bin").read_bytes()).hexdigest()
    assert set(map(int, two["candles"]["btc"])) == set(still)


def test_a_bad_source_stops_only_its_market(monkeypatch):
    def broken(session, code, now):
        raise RuntimeError

    monkeypatch.setitem(sm.SOURCES, "eth", broken)
    monkeypatch.setitem(sm.SOURCES, "sol", lambda s, code, now: {**found_at(now), "second": {}})
    hub, model = Hub(), Model({})
    run_day(hub, model)
    markets = bodies(hub)[0]["markets"]
    assert markets["eth"] == {"outcome": "source problem", "why": "RuntimeError", "cost": 0.0}
    assert markets["sol"]["why"] == "missing" and sorted(model.asked) == ["btc", "xrp"]
    assert "sol" in bodies(hub)[0]["candles"] and "eth" not in bodies(hub)[0]["candles"]


def test_an_answer_that_breaks_the_checks_is_dropped(monkeypatch):
    def broken(*_):
        raise KeyError

    monkeypatch.setattr(sa, "checked", broken)
    hub = Hub()
    run_day(hub, Model({}))
    found = bodies(hub)[0]["markets"]["btc"]
    assert found["outcome"] == "dropped" and found["why"] == "KeyError" and found["cost"] > 0


@pytest.mark.parametrize("lost, asked", [(10, 4), (11, 0)])
def test_the_monthly_cap_counts_lost_runs_at_the_worst_price(lost, asked):
    assert sr.WORST_DAY == pytest.approx(1.76)
    hub, model = Hub(), Model({})
    start = NOW - NOW % DAY - 14 * DAY
    assert sh.day_of(start)[8:] == "01"
    for i in range(lost):
        hub.add(sh.CLAIM, start + i * DAY)
    hub.add(sh.CLAIM, start - DAY)
    run_day(hub, model)
    assert len(model.asked) == asked
    outcomes = {f["outcome"] for f in bodies(hub)[0]["markets"].values()}
    assert outcomes == ({"none"} if asked else {"cap"})


def test_the_cost_of_the_month():
    records = [{"day": "2027-01-02", "cost": 1.0}, {"day": "2027-01-03", "cost": 0.5}, {"day": "2026-12-31", "cost": 9.0}]
    claimed = ["2027-01-02", "2027-01-02", "2027-01-03", "2027-01-04", "2027-01-05", "2026-12-30"]
    assert sh.spent(records, claimed, "2027-01-05", 2.0) == 1.0 + 2.0 + 0.5 + 2.0
    assert sh.spent(records, [*claimed, "2027-01-05"], "2027-01-05", 2.0) == 7.5


def test_a_day_without_a_claim_asks_nothing():
    hub, model = Hub(), Model({})
    with pytest.raises(dr.NotReady, match="claimed"):
        run_day(hub, model, claim=False)
    hub.items[sh.CLAIM] = [{}]
    with pytest.raises(dr.NotReady, match="claims"):
        run_day(hub, model, claim=False)
    assert model.asked == []


def test_the_check_opens_a_day_once(tmp_path):
    hub, env = Hub(), {**ENV, "GITHUB_OUTPUT": str(tmp_path / "out")}
    run_day(hub, Model({}), env=env, claim=False, check=True)
    run_day(hub, Model({}))
    run_day(hub, Model({}), env=env, claim=False, check=True)
    assert (tmp_path / "out").read_text() == "open=true\nopen=false\n"
    model = Model({})
    assert sr.record(ENV, print, lambda: NOW, hub, model, False) == 0 and model.asked == []


def test_only_own_master_copies_count():
    hub = Hub()
    hub.add(sh.ARTIFACT, NOW, {"2027-01-01": b"x"}, head_repository_id=2)
    hub.add(sh.ARTIFACT, NOW, {"2027-01-01": b"x"}, head_branch="feat/other")
    assert sh.loaded(hub, KEYS) == ({}, [])


@pytest.mark.parametrize("spoil", ["unreadable", "expired", "cut", "changed"])
def test_a_history_that_cannot_be_trusted_stops_the_run(spoil):
    hub = Hub()
    for i in range(3):
        run_day(hub, Model({}), NOW + i * DAY)
    files = {p.stem: p.read_bytes() for p in sh.OUT.glob("*.bin")}
    days, hub.items[sh.ARTIFACT] = sorted(files), []
    if spoil == "unreadable":
        files[days[0]] = b"broken"
    if spoil == "cut":
        del files[days[1]]
    if spoil == "changed":
        body = dr.opened(files[days[0]], KEYS, sh.REQUIRED)
        files[days[0]] = dr.sealed({**body, "cost": 0}, KEYS)
    hub.add(sh.ARTIFACT, NOW, files, expired=spoil == "expired")
    model = Model({})
    with pytest.raises(dr.NotReady):
        run_day(hub, model, NOW + 3 * DAY)
    assert model.asked == []


def test_the_first_stored_candle_wins_and_an_old_hole_stays():
    known = {t * HOUR: (1,) * 5 for t in range(100, 200) if t not in (110, 180)}
    hours = {t * HOUR: (2,) * 5 for t in range(90, 210)}
    fresh = sh.new_candles(hours, known)
    assert sorted(t // HOUR for t in fresh) == [180, *range(200, 210)]
    assert sh.new_candles({}, known) == {} and len(sh.new_candles(hours, {})) == sh.FIRST_HOURS
    merged = sh.known_candles([{"candles": {"a": {"0": [1]}}}, {"candles": {"a": {"0": [2], "3600": [3]}}}])
    assert merged == {"a": {0: (1,), 3600: (3,)}}


@pytest.mark.parametrize("closes, name, side", [
    ([100 + i for i in range(80)], "trend", "buy"), ([200 - i for i in range(80)], "trend", "sell"), ([100.0] * 80, "trend", None),
    ([100 + i for i in range(80)], "bounce", "sell"), ([200 - i for i in range(80)], "bounce", "buy"), ([100.0] * 80, "bounce", None)])
def test_the_simple_rules(closes, name, side):
    days = {i * DAY: (c, c + 1, c - 1, c, 1.0) for i, c in enumerate(closes)}
    idea = sh.simple_idea(name, "btc", days, float(closes[-1]), 80 * DAY + 5)
    assert (idea and idea["side"]) == side
    if idea:
        line = [idea["stop"], idea["entry_low"], idea["entry_high"], idea["targets"][0]]
        assert line == sorted(line) if side == "buy" else [line[3], *line[1:3], line[0]] == sorted(line)
        assert idea["until"] - 80 * DAY == 120 * HOUR


def test_the_past_test_is_never_live_and_uses_only_earlier_days():
    found = found_at()
    test = sh.past_test("trend", "btc", found)
    assert test["live"] is False and test["made"] > 0 and test["to"] == end_of(found["hours"])
    later = {**found, "days": {t: c for t, c in found["days"].items() if t + DAY <= test["from"]}}
    assert sh.past_test("trend", "btc", later)["made"] > 0
    assert sh.past_test("trend", "btc", {**found, "days": {}})["made"] == 0


def test_a_new_engine_starts_a_new_record(monkeypatch):
    hub = Hub()
    run_day(hub, Model({"btc": buy("btc")}))
    monkeypatch.setattr(sa, "ENGINE", "another")
    model = Model({})
    run_day(hub, model, NOW + DAY)
    assert "btc" in model.asked and [b["engine"] for b in bodies(hub)][1] == "another"


def test_a_named_idea_is_withdrawn_once():
    hub = Hub()
    run_day(hub, Model({"btc": buy("btc")}))
    ident = bodies(hub)[0]["markets"]["btc"]["idea"]["id"]
    env = {**ENV, "SUGGESTIONS_WITHDRAWN": f"{ident}, unknown"}
    for i in (1, 2):
        run_day(hub, Model({}), NOW + i * DAY, env=env)
    assert [b["withdrawn"] for b in bodies(hub)] == [[], [ident], []]
    assert len(sh.ideas_of(bodies(hub))) == 1


def test_a_look_is_kept_as_it_was(monkeypatch):
    seen = []

    def gate(ideas, results, candles, slots, now, first, looks):
        seen.append((slots["btc"], now, first, looks))
        return {"looks": [*looks, {"day": len(looks)}]}

    monkeypatch.setattr(sh, "gate", gate)
    hub = Hub()
    for i in range(2):
        run_day(hub, Model({}), NOW + i * DAY)
    assert bodies(hub)[1]["looks"] == [{"day": 0}, {"day": 1}]
    assert seen[1] == ([NOW + 90, NOW + DAY + 90], whole_hour(NOW + DAY), NOW + 90, ({"day": 0},))


def test_news_is_read_from_the_log():
    keys = headline_log.state_keys(ENV)
    headline_log.append(dr.STATE, [{"id": "n1", "first_seen": sh.stamp(NOW - HOUR), "title": "old title", "category": "crypto",
                                    "summary_en": "Short text", "summary_fa": "متن کوتاه"}], keys)
    rows = sr.news_rows(ENV)
    assert rows == [{"id": "n1", "seen": NOW - HOUR, "category": "crypto", "text": "Short text", "en": "Short text", "fa": "متن کوتاه"}]
    hub = Hub()
    run_day(hub, Model({}))
    assert bodies(hub)[0]["markets"]["btc"]["input"]["headlines"] == [[1, "crypto", "Short text"]]
    headline_log.log_path(dr.STATE).write_text("broken")
    assert sr.news_rows(ENV) == []


@pytest.mark.parametrize("env, text", [({}, "no state key"), ({"GHEYMAT_STATE_KEY": ENV["GHEYMAT_STATE_KEY"]}, "no model key")])
def test_missing_keys_stop_before_anything_is_asked(env, text):
    with pytest.raises(dr.NotReady, match=text):
        sr.record(env, print, lambda: NOW, Hub(), Model({}), False)


def test_a_failed_run_says_only_what_kind_of_failure(monkeypatch):
    lines = []
    assert sr.main([], {**ENV, "GHEYMAT_STATE_KEY": ""}, lines.append) == 1

    def broken(*_):
        raise ValueError("private words")

    monkeypatch.setattr(sr, "record", broken)
    assert sr.main(["--check"], ENV, lines.append) == 1
    assert "no state key" in lines[0] and "ValueError" in lines[1] and "private" not in lines[1]
