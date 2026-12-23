import ast
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mutate

SOURCE = "def is_big(n):\n    return n > 10\n"
HEAD = "import sys\nsys.path.insert(0, 'tools')\nfrom m import is_big\n\n\n"
WEAK = HEAD + "def test_big():\n    assert is_big(100)\n"
STRONG = HEAD + "def test_edge():\n    assert is_big(11) is True\n    assert is_big(10) is False\n"


def project(tmp_path, test):
    for name, body in (("tools/m.py", SOURCE), ("tests/test_m.py", test)):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return mutate.run(tmp_path, "tools/m.py", ["tests/test_m.py"], mutate.mutants(SOURCE), workers=2)


def survivors(results):
    return [m["change"] for m in results if m["outcome"] == "survived"]


def test_weak_test_leaves_the_boundary_mutants_alive(tmp_path):
    assert survivors(project(tmp_path, WEAK)) == ["> -> >=", "10 -> 11"]


def test_strong_test_kills_every_mutant(tmp_path):
    results = project(tmp_path, STRONG)
    assert [m["outcome"] for m in results] == ["killed"] * 4


def test_broken_baseline_aborts(tmp_path):
    with pytest.raises(SystemExit):
        project(tmp_path, HEAD + "def test_wrong():\n    assert is_big(1)\n")


def test_targets_select_named_definitions_only():
    source = "A = 1\nB = 2\n\n\ndef f(x: int = 0):\n    return x\n\n\ndef g():\n    return 3\n"
    assert [m["text"] for m in mutate.mutants(source, ["A", "g"])] == ["A = 1", "return 3", "return 3"]


def test_changed_lines_cover_additions_and_deletions():
    diff = "@@ -1 +1 @@\n@@ -5,0 +6,2 @@\n@@ -9,2 +11,0 @@\n"
    assert mutate.changed_lines(diff) == {1, 6, 7, 11, 12}
    chosen = [{"line": 2, "end": 6}, {"line": 8, "end": 10}]
    assert mutate.on_lines(chosen, mutate.changed_lines(diff)) == [chosen[0]]


def test_gate_counts_allowed_survivors_and_errors():
    survivor = {"text": "return n > 10", "change": "10 -> 11", "line": 2, "outcome": "survived"}
    killed = dict(survivor, change="> -> >=", outcome="killed")
    allow = [{"file": "f", "line": "return n > 10", "change": "10 -> 11", "reason": "equivalent"}]
    assert mutate.judge([killed, survivor], "f", [], 90, True)[0] is False
    assert mutate.judge([killed, survivor], "f", allow, 100, True)[0] is True
    assert mutate.judge([killed, survivor], "f", [], 90, False)[0] is False
    assert mutate.judge([killed, survivor, survivor], "f", allow, 100, False)[0] is False
    assert mutate.judge([killed, survivor], "f", [], 100, False)[0] is False
    assert mutate.judge([dict(killed, outcome="error")], "f", [], 0, True)[0] is False


def test_full_run_when_the_checks_change():
    assert mutate.needs_full(["tests/test_m.py"], ["tests/test_m.py"])
    assert mutate.needs_full(["tests/mutation/allow.json"], [])
    assert not mutate.needs_full(["tools/m.py"], ["tests/test_m.py"])


TARGETS = json.loads((mutate.HERE / "targets.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("target", TARGETS.values(), ids=TARGETS)
def test_every_named_definition_still_exists(target):
    source = (mutate.ROOT / target["file"]).read_text(encoding="utf-8")
    defined = set().union(*map(mutate.top_level_names, ast.parse(source).body))
    assert set(target.get("names", [])) <= defined
    assert mutate.mutants(source, target.get("names"))


def test_the_workflow_runs_every_target():
    workflow = (mutate.ROOT / ".github/workflows/mutation.yml").read_text(encoding="utf-8")
    matrix = re.search(r"        target:\n((?:          - \w+\n)+)", workflow).group(1)
    assert re.findall(r"- (\w+)", matrix) == list(TARGETS)
