import ast
import copy
import re
from pathlib import Path
from types import SimpleNamespace

import conftest
import pytest
from conftest import file_shares, source_files, thin_files

ROOT = Path(__file__).resolve().parent.parent
TREES = {path.name: ast.parse(path.read_text(encoding="utf-8")) for path in sorted((ROOT / "tools").glob("*.py"))}
WORKFLOWS = "\n".join(path.read_text(encoding="utf-8") for path in sorted((ROOT / ".github").rglob("*.yml")))
MAX_LINES = 60
MAX_REQUIRED = 8
MIN_COPY = 120
FRAMEWORK_NAMES = {"handle_starttag", "build_connection_pool_key_attributes"}


def functions(tree):
    return [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


def long_functions(trees):
    return [f"{file}: {node.name}" for file, tree in trees.items() for node in functions(tree)
            if node.end_lineno - node.lineno + 1 > MAX_LINES]


def required_arguments(node):
    named = node.args.posonlyargs + node.args.args
    required = named[:len(named) - len(node.args.defaults)]
    required += [arg for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults) if default is None]
    return [arg.arg for arg in required if arg.arg != "self"]


def crowded_functions(trees):
    return [f"{file}: {node.name}" for file, tree in trees.items() for node in functions(tree)
            if len(required_arguments(node)) > MAX_REQUIRED]


def shape(node):
    body = ast.Module(copy.deepcopy(node.body), [])
    parts = [*ast.walk(node.args), *ast.walk(body)]
    local = [n.arg for n in parts if isinstance(n, ast.arg)]
    local += [n.id for n in parts if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
    local += [n.name for n in parts if isinstance(n, ast.ExceptHandler) and n.name]
    numbers = {name: f"v{index}" for index, name in enumerate(dict.fromkeys(local))}
    for part in ast.walk(body):
        if isinstance(part, ast.Name):
            part.id = numbers.get(part.id, part.id)
        elif isinstance(part, ast.arg):
            part.arg = numbers[part.arg]
        elif isinstance(part, ast.ExceptHandler) and part.name:
            part.name = numbers[part.name]
    return ast.dump(body)


def copied_functions(trees):
    seen = {}
    for file, tree in trees.items():
        for node in functions(tree):
            seen.setdefault(shape(node), []).append(f"{file}: {node.name}")
    return [places for body, places in seen.items() if len(places) > 1 and len(body) > MIN_COPY]


def defined_names(tree):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name, node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for name in ast.walk(ast.Module([ast.Expr(target) for target in targets], [])):
                if isinstance(name, ast.Name):
                    yield name.id, node
        if isinstance(node, ast.ClassDef):
            yield from ((method.name, method) for method in functions(node) if method in node.body)


def used_names(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, ast.alias):
            yield node.name
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def unused_names(trees, elsewhere=""):
    uses = {}
    for tree in trees.values():
        for name in used_names(tree):
            uses[name] = uses.get(name, 0) + 1
    found = []
    for file, tree in trees.items():
        for name, node in defined_names(tree):
            own = sum(used == name for used in used_names(node))
            special = name.startswith("__") or name in FRAMEWORK_NAMES
            if not special and uses.get(name, 0) <= own and not re.search(rf"\b{name}\b", elsewhere):
                found.append(f"{file}: {name}")
    return found


def test_no_function_is_longer_than_the_limit():
    assert long_functions(TREES) == []


def test_no_function_needs_too_many_arguments():
    assert crowded_functions(TREES) == []


def test_no_function_is_a_copy_of_another():
    assert copied_functions(TREES) == []


def test_no_name_exists_only_for_the_tests():
    assert unused_names(TREES, WORKFLOWS) == []


def test_a_workflow_excuses_only_whole_names():
    trees = {"sample.py": ast.parse("def load():\n    pass\n")}
    assert unused_names(trees, "download") == ["sample.py: load"]
    assert unused_names(trees, "tool.load()") == []


@pytest.mark.parametrize("check, source", [
    (long_functions, "def f():\n" + "    x = 1\n" * MAX_LINES),
    (crowded_functions, "def f(a, b, c, d, e, g, h, *, i, j, k=1):\n    pass\n"),
    (copied_functions, "\n".join(f"def {n}({n}s):\n    {n}t = {n}s + 1\n    return [{n}t, {n}s, len({n}s)]" for n in "fg")),
    (copied_functions, "\n".join(
        f"def {n}(a):\n    try:\n        return sorted(a, key=lambda {n}x: -{n}x)\n    except ValueError as {n}e:\n        raise a({n}e)"
        for n in "fg")),
    (unused_names, "LIMIT = 1\n"),
    (unused_names, "async def lost():\n    pass\n"),
    (unused_names, "def f():\n    return f()\n"),
    (unused_names, "class A:\n    def lost(self):\n        pass\nA()\n"),
])
def test_each_check_finds_a_planted_case(check, source):
    assert len(check({"sample.py": ast.parse(source)})) == 1


@pytest.mark.parametrize("check, source", [
    (long_functions, "def f():\n" + "    x = 1\n" * (MAX_LINES - 1)),
    (crowded_functions, "def f(self, a, b, c, d, e, g, h, i, j=1, *, k=2):\n    pass\n"),
    (copied_functions, "def f(a):\n    return [a, len(a), sum(a), 1]\ndef g(a):\n    return [a, len(a), sum(a), 2]\n"),
    (unused_names, "LIMIT = 1\nprint(LIMIT)\n"),
])
def test_each_check_accepts_a_good_case(check, source):
    assert check({"sample.py": ast.parse(source)}) == []


def test_a_file_under_the_coverage_limit_is_named(tmp_path):
    missing = {"full.py": [], "edge.py": [1], "thin.py": [1, 2]}

    class Report:
        def analysis2(self, file):
            return file, list(range(10)), [], missing[Path(file).name], ""

    files = [tmp_path / name for name in missing]
    assert thin_files(file_shares(Report(), files), tmp_path, 90) == ["thin.py 80.0%"]


def test_an_empty_file_counts_as_covered(tmp_path):
    class Report:
        def analysis2(self, file):
            return file, [], [], [], ""

    assert thin_files(file_shares(Report(), [tmp_path / "empty.py"]), tmp_path, 90) == []


def test_new_folders_are_searched_and_installed_packages_are_not(tmp_path):
    for name in ("top.py", "new/deep.py", "node_modules/other.py"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("")
    assert source_files(tmp_path) == [tmp_path / "new/deep.py", tmp_path / "top.py"]


@pytest.mark.parametrize("missed, status", [(20, pytest.ExitCode.OK), (21, pytest.ExitCode.TESTS_FAILED)])
def test_the_merge_check_has_its_own_coverage_minimum(monkeypatch, missed, status):
    class Report:
        def analysis2(self, file):
            missing = range(missed) if Path(file) == conftest.MERGE_CHECK else []
            return file, list(range(100)), [], list(missing), ""

    monkeypatch.setattr(conftest, "measured_coverage", lambda config: Report())
    session = SimpleNamespace(config=None, exitstatus=pytest.ExitCode.OK)
    conftest.pytest_sessionfinish(session, session.exitstatus)
    assert session.exitstatus == status
