import ast
import json
import sys
import threading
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
    return mutate.run(tmp_path, "tools/m.py", ["tests/test_m.py"], mutate.mutants(SOURCE), None, 2, threading.Semaphore(2))[0]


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


def test_a_run_that_dies_without_a_result_is_an_error_not_a_kill(tmp_path):
    path = tmp_path / "test_dies.py"
    path.write_text("import os\n\n\ndef test_dies():\n    os._exit(1)\n", encoding="utf-8")
    assert mutate.outcome(mutate.run_tests(tmp_path, ["test_dies.py"], 60)) == "error"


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


def fake_run(monkeypatch, changed, outcome="killed"):
    seen = []

    def run(root, file, tests, chosen, names, workers, slots):
        seen.append(file)
        return [dict(chosen[0], outcome=outcome)], 0

    monkeypatch.setattr(mutate, "run", run)
    monkeypatch.setattr(mutate, "git", lambda *args: "\n".join(changed) if "--name-only" in args else "@@ -1 +1,9999 @@")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return seen


def test_a_run_without_a_base_covers_every_target(monkeypatch, capsys):
    seen = fake_run(monkeypatch, [])
    assert mutate.main([]) == 0
    assert sorted(seen) == sorted(target["file"] for target in TARGETS.values())
    out = capsys.readouterr().out
    assert all(f"PASS {name} " in out for name in TARGETS)


def test_a_pull_request_runs_only_targets_it_touched(monkeypatch, capsys):
    seen = fake_run(monkeypatch, ["tools/window.py"])
    assert mutate.main(["--base", "HEAD^1"]) == 0
    assert seen == ["tools/window.py"]
    assert "mutation: 1 targets run, 0 failed" in capsys.readouterr().out


@pytest.mark.parametrize("changed", [["README.md"], ["tools/endpoints.py"], [".github/workflows/report.yml"]])
def test_an_unrelated_pull_request_is_skipped(monkeypatch, capsys, changed):
    seen = fake_run(monkeypatch, changed)
    assert mutate.main(["--base", "HEAD^1"]) == 0
    assert not seen
    assert "mutation: skipped, nothing relevant changed" in capsys.readouterr().out


@pytest.mark.parametrize("changed", [".github/workflows/ci.yml", "tests/conftest.py"])
def test_a_changed_mutation_setup_runs_every_target(monkeypatch, changed):
    seen = fake_run(monkeypatch, [changed])
    assert mutate.main(["--base", "HEAD^1"]) == 0
    assert len(seen) == len(TARGETS)


def test_a_changed_helper_runs_the_targets_whose_tests_import_it(monkeypatch):
    seen = fake_run(monkeypatch, ["tests/test_live_first.py"])
    assert mutate.main(["--base", "HEAD^1"]) == 0
    assert "tools/feed_guard.py" in seen and "tools/window.py" not in seen


def test_a_failing_target_fails_the_run_after_every_target(monkeypatch, capsys):
    seen = fake_run(monkeypatch, [], outcome="error")
    assert mutate.main([]) == 1
    assert len(seen) == len(TARGETS)
    assert f"mutation: {len(TARGETS)} targets run, {len(TARGETS)} failed" in capsys.readouterr().out
