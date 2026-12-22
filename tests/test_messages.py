import json
import pathlib
import sys

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import gheymat_messages as gm
import verify_sealed

ENTRY = {"id": "a", "kind": "offer", "publishedAt": "2026-12-01T10:00:00Z",
         "title": {"en": "Title", "fa": "عنوان"}, "body": {"en": "Body", "fa": "متن"}}


def test_committed_source_is_valid():
    gm.build(json.loads(gm.SOURCE.read_text(encoding="utf-8")))


def test_valid_entries_round_trip():
    source = {"messages": [ENTRY, {**ENTRY, "id": "b", "kind": "notice", "expiresAt": "2027-01-01T00:00:00Z"}]}
    assert gm.build(source) == source


@pytest.mark.parametrize("messages", [
    None,
    {},
    ["x"],
    [ENTRY, ENTRY],
    [{**ENTRY, "kind": "other"}],
    [{**ENTRY, "id": " "}],
    [{**ENTRY, "title": {"en": "Title"}}],
    [{**ENTRY, "body": {"en": "Body", "fa": ""}}],
    [{**ENTRY, "publishedAt": "2026-12-01"}],
    [{**ENTRY, "expiresAt": "soon"}],
    [{**ENTRY, "expireAt": "2027-01-01T00:00:00Z"}],
    [{k: v for k, v in ENTRY.items() if k != "body"}],
])
def test_invalid_sources_are_rejected(messages):
    with pytest.raises(ValueError):
        gm.build({"messages": messages})


def test_publish_writes_logical_path_and_never_raises(tmp_path):
    written = {}
    doc = gm.publish(lambda logical, obj: written.update({logical: obj}))
    assert written == {"v1/messages": doc}
    broken = tmp_path / "m.json"
    broken.write_text("{", encoding="utf-8")
    logs = []
    assert gm.publish(lambda *_: 1 / 0, logs.append, broken) is None
    assert gm.publish(lambda *_: 1 / 0, logs.append, tmp_path / "absent.json") is None
    assert gm.publish(lambda *_: 1 / 0, logs.append) is None
    assert len(logs) == 3


def test_sealed_inclusion():
    assert "messages" in verify_sealed.relative_logicals(["ai"], {"usd"})
    assert "messages" not in verify_sealed.relative_logicals(["core"], {"usd"})
