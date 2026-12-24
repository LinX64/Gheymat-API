import base64
import calendar
import pathlib
import sys
import time
from types import SimpleNamespace

import pytest
import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))

import accuracy_report as ar
import endpoints
import headline_log
import price_check as pc
import feed_sources
from test_live_first import both, mod, quiet_state_file, run_main

KEY = base64.b64encode(bytes(range(32))).decode()
NOON = 1798016400
WORLD_GOLD_OPEN = pc.world_gold_open
BOOK = {"bids": [["99", "1"]], "asks": [["101", "1"]]}
WORKFLOW = pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "gheymat-latest.yml"


def book(price):
    return Resp({"bids": [[price, "1"]], "asks": [[price, "1"]]})


class Resp:
    def __init__(self, doc, status=200):
        self.doc, self.status_code = doc, status

    def json(self):
        return self.doc


class Http:
    def __init__(self, usd=None):
        self.reply = usd or Resp(BOOK)
        self.calls = []

    def get(self, url, timeout, allow_redirects):
        self.calls.append((url, timeout, allow_redirects))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class Inline:
    def __init__(self, target, args, daemon):
        assert daemon is True
        self.run = lambda: target(*args)

    def start(self):
        self.run()


class Never(Inline):
    def start(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "threading", SimpleNamespace(Thread=Inline))
    return {pc.FLAG: "usd", "GHEYMAT_STATE_DIR": str(tmp_path / "state"), "GHEYMAT_STATE_KEY": KEY}


def stamp(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def rates(usd=100):
    return [{"code": "usd", "buy": 98, "sell": usd, "price": None}, {"code": "eur", "sell": 1}]


def run(env, http, ours=None, age=0, log=print):
    check = pc.start(env, http)
    pc.finish(check, rates() if ours is None else ours, {"usd": stamp(time.time() - age)}, env, log)
    return saved(env)


def saved(env):
    path = pathlib.Path(env["GHEYMAT_STATE_DIR"]) / pc.FILE_NAME
    return headline_log.read_sealed(path, headline_log.state_keys(env, pc.INFO)) if path.exists() else None


@pytest.mark.parametrize("change", [{pc.FLAG: "off"}, {pc.FLAG: ""}, {pc.FLAG: "on"}, {"GHEYMAT_STATE_DIR": ""},
                                    {"GHEYMAT_STATE_KEY": ""}, {"GHEYMAT_STATE_KEY": "bad"}])
def test_nothing_is_read_or_saved_without_the_flag_a_folder_and_a_key(env, change):
    http, lines = Http(), []
    assert pc.start({**env, **change}, http, lines.append) is None and http.calls == []
    assert lines == ([] if change.get(pc.FLAG) in ("off", "") else ["price check: not started"])
    pc.finish(None, rates(), {}, env)
    assert saved(env) is None


def test_a_sample_holds_the_ratio_to_our_price_and_is_unreadable_outside(env):
    http = Http()
    assert run(env, http, rates(usd=80)) == {"usd": [[pytest.approx(time.time(), abs=5), "ok", 1.25, 100.0, 80.0]]}
    assert http.calls == [(endpoints.CHECK_USD, pc.TIMEOUT, False)]
    raw = (pathlib.Path(env["GHEYMAT_STATE_DIR"]) / pc.FILE_NAME).read_bytes()
    assert b'"usd"' not in raw + base64.b64decode(raw)


@pytest.mark.parametrize("reply, status", [
    (requests.Timeout("x"), "failed"), (Resp(BOOK, 503), "failed"), (Resp(BOOK, 302), "failed"),
    (Resp({}), "bad"), (Resp([]), "bad"), (Resp({"bids": [], "asks": []}), "bad"),
    (Resp({"bids": [["0", "1"]], "asks": [["101", "1"]]}), "bad"),
    (Resp({"bids": [["102", "1"]], "asks": [["101", "1"]]}), "bad"),
    (Resp({"bids": [["nan", "1"]], "asks": [["101", "1"]]}), "bad"),
    (Resp({"bids": [["990", "1"]], "asks": [["1010", "1"]]}), "scale"),
    (Resp({"bids": [["9.9", "1"]], "asks": [["10.1", "1"]]}), "scale"),
])
def test_a_bad_answer_is_named(env, reply, status):
    row = run(env, Http(reply))["usd"][0]
    assert row[1] == status and row[4] == 100.0


OUNCE = {"symbol": "XAU", "currency": "USD", "price": 4147.13024}


class Pair(Http):
    def __init__(self, usd=None, **ounce):
        super().__init__(usd)
        self.ounce = Resp({**OUNCE, "updatedAt": stamp(time.time()), **ounce})

    def get(self, url, timeout, allow_redirects):
        reply = super().get(url, timeout, allow_redirects)
        return reply if url == endpoints.CHECK_USD else self.ounce


@pytest.fixture(autouse=True)
def gold_always_open(monkeypatch):
    monkeypatch.setattr(pc, "world_gold_open", lambda at: True)


def gram_row(env, http):
    env[pc.FLAG] = "gram"
    check = pc.start(env, http)
    pc.finish(check, [{"code": "gram", "sell": 8000}], {"gram": stamp(time.time())}, env)
    return saved(env)["gram"][0]


def test_gold_is_compared_with_the_world_price_in_our_money(env):
    http = Pair()
    assert gram_row(env, http)[1:] == ["ok", pytest.approx(1.25), pytest.approx(10000), 8000.0]
    assert [call[0] for call in http.calls] == [endpoints.CHECK_USD, endpoints.METAL_PRICE.format("XAU")]


@pytest.mark.parametrize("ounce", [{"price": 0}, {"price": None}, {"symbol": "XAG"}, {"currency": "EUR"},
                                   {"updatedAt": "2026-01-01T00:00:00Z"}, {"updatedAt": None}])
def test_a_wrong_or_old_world_price_is_not_used(env, ounce):
    assert gram_row(env, Pair(**ounce))[1:3] == ["bad", None]


@pytest.mark.parametrize("moment, is_open", [
    ("2026-12-25T20:59:00Z", True), ("2026-12-25T21:00:00Z", False), ("2026-12-26T10:00:00Z", False),
    ("2026-12-27T22:59:00Z", False), ("2026-12-27T23:00:00Z", True), ("2026-12-28T10:00:00Z", True)])
def test_world_gold_is_closed_at_the_weekend(moment, is_open):
    at = calendar.timegm(time.strptime(moment, "%Y-%m-%dT%H:%M:%SZ"))
    assert WORLD_GOLD_OPEN(at) is is_open


def test_gold_is_not_asked_for_while_its_market_is_closed(env, monkeypatch):
    monkeypatch.setattr(pc, "world_gold_open", lambda at: False)
    env[pc.FLAG] = "usd,gram"
    http = Pair()
    assert set(run(env, http)) == {"usd"} and len(http.calls) == 1


def test_gold_is_not_compared_when_its_first_part_is_missing(env):
    http = Pair(Resp(BOOK, 503))
    assert gram_row(env, http)[1:3] == ["failed", None] and len(http.calls) == 1


def test_the_summary_counts_the_share_close_to_the_usual_ratio():
    assert pc.summary(rows([1.0] * 7 + [1.019, 0.981, 1.021]))["closeShare"] == pytest.approx(0.9)
    assert pc.summary([])["closeShare"] is None


def test_a_price_far_off_counts_as_a_miss_and_a_failed_answer_does_not():
    data = rows([1.0] * 3) + rows([3.0], NOON + 600, "scale") + rows([1.0], NOON + 660, "failed")
    assert pc.summary(data)["closeShare"] == pytest.approx(0.75)
    assert pc.summary(rows([3.0], NOON, "scale"))["closeShare"] == 0


@pytest.mark.parametrize("ours", [[], rates(usd=0), rates(usd=None), rates(usd=float("inf"))])
def test_no_usable_price_of_ours_gives_no_ratio(env, ours):
    assert run(env, Http(), ours)["usd"][0][1:3] == ["ours", None]


def test_an_old_price_of_ours_is_not_compared(env):
    assert run(env, Http(), age=pc.MAX_AGE + 60)["usd"][0][1:3] == ["ours", None]


def test_a_price_without_a_reading_time_is_not_compared(env):
    pc.finish(pc.start(env, Http()), rates(), {}, env)
    assert saved(env)["usd"][0][1] == "ours"


def test_an_unfinished_answer_is_not_waited_for(env, monkeypatch):
    monkeypatch.setattr(pc, "threading", SimpleNamespace(Thread=Never))
    assert run(env, Http())["usd"][0][1:] == ["late", None, None, 100.0]


def test_a_thread_that_cannot_start_is_ignored(env, monkeypatch):
    def refuse(**kwargs):
        raise RuntimeError("no threads")
    monkeypatch.setattr(pc, "threading", SimpleNamespace(Thread=refuse))
    lines = []
    assert pc.start(env, Http(), lines.append) is None and lines == ["price check: not started (RuntimeError)"]


def test_the_file_keeps_only_the_newest_rows(env, monkeypatch):
    monkeypatch.setattr(pc, "MAX_ROWS", 3)
    for price in ("100", "101", "102", "103"):
        state = run(env, Http(book(price)))
    assert [r[3] for r in state["usd"]] == [101.0, 102.0, 103.0]


def test_an_unreadable_file_is_set_aside_and_restarted(env):
    path = pathlib.Path(env["GHEYMAT_STATE_DIR"]) / pc.FILE_NAME
    path.parent.mkdir()
    path.write_bytes(b"broken")
    assert len(run(env, Http())["usd"]) == 1
    assert path.with_name(path.name + ".corrupt").read_bytes() == b"broken"


def test_a_failed_save_is_logged_by_type_only(env, monkeypatch):
    def refuse(*args):
        raise OSError("private detail")
    monkeypatch.setattr(pc.headline_log, "write_sealed", refuse)
    lines = []
    assert run(env, Http(), log=lines.append) is None and lines == ["price check: skipped (OSError)"]


def rows(ratios, start=NOON, status="ok"):
    return [[start + i * 60, status, ratio, 100.0 * ratio, 100.0] for i, ratio in enumerate(ratios)]


def test_the_summary_measures_each_ratio_against_the_ones_before_it():
    out = pc.summary(rows([1.01, 1.0, 1.02, 1.01, 1.01, 1.0605, 1.01, 1.01]))
    assert out["count"] == 8 and out["median"] == 1.01 and out["rejected"] == {} and out["outsideHours"] == 0
    assert out["largest"] == {"at": NOON + 300, "deviation": pytest.approx(0.05)}
    assert out["spread"] == pytest.approx(0.0075)
    assert (out["first"], out["last"]) == (NOON, NOON + 420)
    assert out["longestUnchanged"] == 2


@pytest.mark.parametrize("ours, theirs, expected", [
    ([100.0, 100.0, 100.0, 101.0], [100.0, 101.0, 102.0, 103.0], (1, 3)),
    ([100.0, 101.0, 102.0, 103.0], [100.0, 100.0, 100.0, 101.0], (3, 1)),
])
def test_the_summary_shows_which_side_stood_still(ours, theirs, expected):
    out = pc.summary([[NOON + i * 60, "ok", b / a, b, a] for i, (a, b) in enumerate(zip(ours, theirs))])
    assert (out["longestUnchanged"], out["ourLongestUnchanged"]) == expected


def test_the_rolling_median_follows_a_lasting_shift():
    out = pc.summary(rows([1.0] * 30 + [1.1] * 30))
    assert out["largest"] == {"at": NOON + 1800, "deviation": pytest.approx(0.1)}
    late = pc.summary(rows([1.0] * 30 + [1.1] * 30 + [1.21]))
    assert late["largest"]["deviation"] == pytest.approx(0.1)


def test_rejected_and_closed_hour_rows_are_counted_but_never_measured():
    data = rows([1.0, 1.0]) + rows([10.0], NOON + 600, "scale") + [[NOON + 660, "late", None, None, 100.0]]
    out = pc.summary(data + rows([1.5], NOON + 8 * 3600))
    assert out["count"] == 2 and out["median"] == 1.0 and out["largest"] is None
    assert out["rejected"] == {"scale": 1, "late": 1} and out["outsideHours"] == 1


@pytest.mark.parametrize("data, count", [([], 0), (rows([1.2]), 1), ([[NOON, "failed", None, None, 100.0]], 0)])
def test_a_short_history_has_no_spread(data, count):
    out = pc.summary(data)
    assert out["count"] == count and out["spread"] is None and out["largest"] is None
    assert out["median"] == (1.2 if count else None) and out["longestUnchanged"] == count


def test_the_report_reads_the_file_and_survives_a_missing_or_broken_one(env):
    lines = []
    folder = pathlib.Path(env["GHEYMAT_STATE_DIR"])
    assert pc.report(folder, env, lines.append) is None and lines == []
    run(env, Http())
    assert set(pc.report(folder, env, lines.append)) == {"usd"} and lines == []
    (folder / pc.FILE_NAME).write_bytes(b"broken")
    assert pc.report(folder, env, lines.append) is None and lines == ["report: price check failed (LogError)"]


def test_the_nightly_report_carries_the_summary_only_inside_its_body(env, monkeypatch):
    monkeypatch.setattr(ar, "evaluate_code", lambda *args: {})
    monkeypatch.setattr(ar, "switch_outcome", lambda *args: {})
    run(env, Http())
    lines = []
    body, summary = ar.build(env, {"codes": {}}, NOON, lines.append, lambda: 0.0, 0.0, env["GHEYMAT_STATE_DIR"], None)
    assert set(body["priceCheck"]) == {"usd"}
    assert "priceCheck" not in summary and not any("price check" in line for line in lines)


def published(monkeypatch, tmp_path, name, flag, get):
    monkeypatch.setenv(pc.FLAG, flag)
    monkeypatch.setenv("GHEYMAT_STATE_DIR", str(tmp_path / name / "state"))
    run_main(monkeypatch, tmp_path / name, both, args=("--history",))
    monkeypatch.setenv("GHEYMAT_STATE_KEY", KEY)
    monkeypatch.setattr(feed_sources.usd_ticker, "fetch", lambda *args: {})
    monkeypatch.setattr(mod, "refresh_pound_rate", lambda *args: None)
    monkeypatch.setattr(mod, "write_crypto_markets", lambda *args: None)
    monkeypatch.setattr(requests, "get", get)
    assert mod.main() == 0
    out = tmp_path / name / "out"
    files = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
    return (files, mod.load_published(out, "v1/latest", None)["rates"],
            mod.load_published(out, "health", None)["fingerprint"])


def test_published_documents_are_the_same_with_the_check_on(env, monkeypatch, tmp_path):
    (tmp_path / "off").mkdir()
    (tmp_path / "on").mkdir()

    def refuse(*args, **kwargs):
        raise AssertionError("no call expected")
    off = published(monkeypatch, tmp_path, "off", "off", refuse)
    http = Http(book("2670000"))
    on = published(monkeypatch, tmp_path, "on", "usd", http.get)
    assert on == off and len(http.calls) == 1
    assert not (tmp_path / "off" / "state" / pc.FILE_NAME).exists()
    env["GHEYMAT_STATE_DIR"] = str(tmp_path / "on" / "state")
    assert saved(env)["usd"][0][1] == "scale"


def test_the_check_still_runs_while_a_source_is_paused(env, monkeypatch, tmp_path, capsys):
    (tmp_path / "paused").mkdir()
    monkeypatch.setenv("GHEYMAT_ORDER", "live-first")
    quiet_state_file(tmp_path, monkeypatch)
    http = Http(book("2670000"))
    published(monkeypatch, tmp_path, "paused", "usd", http.get)
    assert "live: quiet" in capsys.readouterr().out and len(http.calls) == 1
    env["GHEYMAT_STATE_DIR"] = str(tmp_path / "paused" / "state")
    assert len(saved(env)["usd"]) == 1


def test_the_flag_is_off_unless_the_repository_says_otherwise():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count("GHEYMAT_PRICE_CHECK: ${{ vars.GHEYMAT_PRICE_CHECK || 'off' }}\n") == 1
