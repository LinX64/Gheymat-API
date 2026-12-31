import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import gheymat_clearing
import gheymat_messages
import gheymat_reader
import gheymat_seal
import live_documents as ld
import verify_sealed

NOW = 1_800_000_000
PAYLOAD = bytes(range(32))
OWNER = gheymat_seal.Ed25519PrivateKey.from_private_bytes(bytes(32))


def stamp(hours):
    return datetime.fromtimestamp(NOW - hours * 3600, UTC).isoformat()


def documents():
    found = {name: {field: [] for field in fields} for name, fields in ld.FIELDS.items()}
    for name, fields in ld.ROW_FIELDS.items():
        found[name].update(generated_at=stamp(2), markets=[
            {**dict.fromkeys(fields, "secret"), "id": group, "group": group, "kind": group, "price_at": stamp(1)}
            for group in sorted(ld.GROUPS[name])])
    found[ld.BRIEF]["generatedAt"] = stamp(3)
    found[ld.FACTS] = {"generated_at": stamp(2), "markets": [
        {"market_id": name, "price": "secret", "price_at": stamp(2)} for name in ("btc", "eth", "sol", "xrp")]}
    found[ld.gheymat_markets.MARKETS] = {"generatedAt": stamp(1), "groups": [{"id": "metals", "rows": [
        {"code": "silver", "price": "secret", "asOf": stamp(4)}, {"code": "copper", "price": "secret", "previous": 5, "asOf": stamp(2)}]}]}
    for name, source in ld.SOURCES.items():
        found[name] = source.build(json.loads(source.SOURCE.read_text(encoding="utf-8")))
    return found


class Feed:
    def __init__(self, docs, age=0.5):
        sealer = gheymat_seal.Sealer(PAYLOAD, OWNER)
        self.answers = {f"{ld.endpoints.FEED}/v1/{sealer.opaque_path(name)}": sealer.seal(name, doc, issued=int(NOW - age * 3600))
                        for name, doc in docs.items()}

    def get(self, url, timeout):
        found = self.answers.get(url)
        return SimpleNamespace(status_code=200 if found else 404, json=lambda: found)


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", gheymat_seal.b64(PAYLOAD))
    monkeypatch.setattr(verify_sealed, "PUBLIC_KEY_B64", gheymat_seal.b64(OWNER.public_key().public_bytes_raw()))


def run(docs, age=0.5):
    lines = []
    return ld.main(Feed(docs, age), NOW, lines.append), lines


def test_fresh_documents_pass_and_only_ages_are_printed():
    code, lines = run(documents())
    assert code == 0 and len(lines) == 7 and all(": ok (sealed 0.5 h ago" in line for line in lines)
    assert "made 2.0 h ago; crypto 1.0 h; analysts: absent" in lines[0]
    assert "v1/invest/facts: ok (sealed 0.5 h ago; made 2.0 h ago; btc 2.0 h; eth 2.0 h; sol 2.0 h; xrp 2.0 h)" in lines
    assert "secret" not in "".join(lines) and not any(name in "".join(lines) for name in ("http", "/d/"))


def test_the_mode_of_the_analysts_is_named():
    docs = documents()
    docs[ld.SUGGESTIONS]["analysts"] = {"mode": "gate"}
    assert "analysts: gate" in run(docs)[1][0]


@pytest.mark.parametrize("name,change,problem", [
    (ld.SUGGESTIONS, {"generated_at": stamp(27)}, "too old"),
    (ld.BRIEF, {"generatedAt": stamp(25)}, "too old"),
    (ld.FACTS, {"generated_at": stamp(27)}, "too old"),
    (ld.FACTS, {"markets": []}, "no btc, no eth, no sol, no xrp"),
    (ld.MARKETS, {"markets": []}, "no energy, no forex, no metals"),
    (ld.MARKETS, {"markets": [{"id": "gold", "group": "metals", "price_at": stamp(97)}]}, "gold price too old"),
    (ld.MARKETS, {"markets": [{"id": "gold", "price_at": stamp(1)}]}, "gold without credit"),
    (gheymat_messages.LOGICAL, {"messages": ["other"]}, "not the same as its source file"),
    (gheymat_clearing.LOGICAL, {"holidays": []}, "not the same as its source file"),
])
def test_a_problem_is_named_and_fails_the_check(name, change, problem):
    docs = documents()
    docs[name].update(change)
    code, lines = run(docs)
    assert code == 1 and [problem in line for line in lines].count(True) == 1


def test_a_missing_field_and_a_missing_document_are_named():
    docs = documents()
    del docs[ld.SUGGESTIONS]["record"], docs[ld.BRIEF]
    code, lines = run(docs)
    assert code == 1 and "no record" in lines[0] and "status 404" in lines[2]


def test_a_seal_the_app_would_refuse_fails():
    _, lines = run(documents(), age=25)
    assert ["EnvelopeError" in line for line in lines] == [False, False, True, True, False, False, False]
    assert all("EnvelopeError" in line for line in run(documents(), age=7 * 24 + 1)[1])


def test_a_document_signed_by_someone_else_fails(monkeypatch):
    stranger = gheymat_seal.Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    monkeypatch.setattr(verify_sealed, "PUBLIC_KEY_B64", gheymat_seal.b64(stranger.public_key().public_bytes_raw()))
    code, lines = run(documents())
    assert code == 1 and all("EnvelopeError" in line for line in lines)


def test_no_key_means_no_check(monkeypatch):
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY")
    assert gheymat_reader.Reader.from_env() is None and run(documents()) == (1, ["live documents: no key"])


def test_each_market_tells_its_series_length_and_a_missing_change_and_absent_markets_are_named():
    docs = documents()
    docs[ld.MARKETS]["markets"][0] |= {"daily": {"t": ["2026-01-05T00:00:00Z", "2026-01-06T00:00:00Z"], "c": [1, 2]}, "change_percent": 1}
    code, lines = run(docs)
    assert code == 0
    assert "energy 1.0 h, 2 days since 2026-01-05;" in lines[1] and "forex 1.0 h, 0 days, no change" in lines[1]
    assert "absent brent; absent copper" in lines[1] and "absent brent" not in lines[0]
    assert lines[-1].endswith("made 1.0 h ago; silver 4.0 h, no previous; copper 2.0 h; "
                              "absent brent; absent wti; absent natgas; absent platinum; absent palladium)")


def test_the_raw_rows_never_fail_the_check_and_odd_rows_keep_the_other_facts():
    docs = documents()
    docs[ld.MARKETS]["markets"][0]["daily"] = None
    docs[ld.gheymat_markets.MARKETS]["groups"][0]["rows"][0].pop("asOf")
    code, lines = run(docs)
    assert code == 0 and "energy 1.0 h, 0 days, no change" in lines[1] and "silver unreadable; copper 2.0 h" in lines[-1]
    del docs[ld.gheymat_markets.MARKETS]
    code, lines = run(docs)
    assert code == 0 and lines[-1].startswith("v1/markets: PROBLEM: status 404")


def answered(state, chart=None, news=None):
    return {"market_id": "btc", "state": state, "chart": chart and {"line": chart}, "news": news and {"line": news}}


def test_answers_are_counted_and_only_a_coin_without_one_is_a_problem():
    line = {"en": "a", "fa": "b"}
    docs = documents()
    docs[ld.SUGGESTIONS]["analysts"] = {"mode": "unproven", "verdicts": [answered("quiet", line, line), answered("quiet"), answered("failed")]}
    code, lines = run(docs)
    assert code == 1
    assert "1 coins without an answer" in lines[0]
    assert "answers 3: failed 1, quiet 2; with a text: chart 1, news 1" in lines[0]
    assert "btc" not in lines[0].split("answers 3")[1]


def test_a_quiet_answer_without_a_text_is_no_problem():
    docs = documents()
    docs[ld.SUGGESTIONS]["analysts"] = {"mode": "unproven", "verdicts": [answered("quiet")]}
    assert "without an answer" not in run(docs)[1][0]


def test_no_answers_at_all_is_a_problem():
    docs = documents()
    docs[ld.SUGGESTIONS]["analysts"] = {"mode": "unproven", "verdicts": []}
    assert "PROBLEM: no answers" in run(docs)[1][0]
