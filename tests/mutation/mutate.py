from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import multiprocessing
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
FORK = multiprocessing.get_context("forkserver")
PRELOAD = ["__main__", "pytest", "requests", "bs4", "cryptography.hazmat.primitives.ciphers.aead",
           "cryptography.hazmat.primitives.asymmetric.ed25519"]
IGNORE = shutil.ignore_patterns(".git", "node_modules", "__pycache__", ".venv", ".pytest_cache", "*.pyc")
SWAPS = {
    ast.Lt: (ast.LtE, ast.GtE), ast.LtE: (ast.Lt, ast.Gt), ast.Gt: (ast.GtE, ast.LtE), ast.GtE: (ast.Gt, ast.Lt),
    ast.Eq: (ast.NotEq,), ast.NotEq: (ast.Eq,), ast.Is: (ast.IsNot,), ast.IsNot: (ast.Is,),
    ast.In: (ast.NotIn,), ast.NotIn: (ast.In,),
}
ARITHMETIC = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
              ast.FloorDiv: ast.Mult, ast.Mod: ast.Mult, ast.Pow: ast.Mult}
SYMBOLS = {
    ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!=", ast.Is: "is",
    ast.IsNot: "is not", ast.In: "in", ast.NotIn: "not in", ast.Add: "+", ast.Sub: "-", ast.Mult: "*",
    ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%", ast.Pow: "**", ast.And: "and", ast.Or: "or",
}


def is_main_guard(node) -> bool:
    return isinstance(node, ast.If) and "__name__" in ast.dump(node.test)


def is_text(node) -> bool:
    return isinstance(node, ast.JoinedStr) or any(
        isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)) for n in ast.walk(node))


def top_level_names(node) -> set[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Assign):
        return {n.id for target in node.targets for n in ast.walk(target) if isinstance(n, ast.Name)}
    return set()


def walk(node):
    yield node
    for field, value in ast.iter_fields(node):
        if field in ("annotation", "returns"):
            continue
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ast.AST) and not is_main_guard(child):
                yield from walk(child)


def setter(target, attribute, value):
    return lambda: setattr(target, attribute, value)


def item_setter(items, index, value):
    return lambda: items.__setitem__(index, value)


def constant_mutations(node):
    if isinstance(node.value, bool):
        yield f"{node.value} -> {not node.value}", setter(node, "value", not node.value)
    elif isinstance(node.value, int):
        yield f"{node.value} -> {node.value + 1}", setter(node, "value", node.value + 1)
    elif isinstance(node.value, float):
        new = node.value * 1.5 if node.value else 1.0
        yield f"{node.value} -> {new:g}", setter(node, "value", new)


def mutations(node):
    if isinstance(node, ast.Compare):
        for index, op in enumerate(node.ops):
            for new in SWAPS.get(type(op), ()):
                yield f"{SYMBOLS[type(op)]} -> {SYMBOLS[new]}", item_setter(node.ops, index, new())
    elif isinstance(node, ast.BoolOp):
        new = ast.Or if isinstance(node.op, ast.And) else ast.And
        yield f"{SYMBOLS[type(node.op)]} -> {SYMBOLS[new]}", setter(node, "op", new())
    elif isinstance(node, (ast.BinOp, ast.AugAssign)) and type(node.op) in ARITHMETIC:
        operands = [node.left, node.right] if isinstance(node, ast.BinOp) else [node.value]
        if not any(map(is_text, operands)):
            new = ARITHMETIC[type(node.op)]
            yield f"{SYMBOLS[type(node.op)]} -> {SYMBOLS[new]}", setter(node, "op", new())
    elif isinstance(node, ast.Constant):
        yield from constant_mutations(node)
    elif isinstance(node, ast.Return) and node.value is not None:
        if not (isinstance(node.value, ast.Constant) and node.value.value is None):
            yield "return value -> None", setter(node, "value", ast.Constant(None))


def removable_nots(node):
    for field, value in ast.iter_fields(node):
        for index, child in enumerate(value if isinstance(value, list) else [value]):
            if isinstance(child, ast.UnaryOp) and isinstance(child.op, ast.Not):
                apply = (item_setter(value, index, child.operand) if isinstance(value, list)
                         else setter(node, field, child.operand))
                yield child, "not x -> x", apply


def sites(tree, names=None):
    for statement in tree.body:
        if is_main_guard(statement) or (names and not top_level_names(statement) & set(names)):
            continue
        for node in walk(statement):
            for change, apply in mutations(node):
                yield node, change, apply
            yield from removable_nots(node)


def mutants(source: str, names=None) -> list[dict]:
    lines = source.split("\n")
    return [{"index": index, "line": node.lineno, "end": node.end_lineno, "text": lines[node.lineno - 1].strip(),
             "change": change}
            for index, (node, change, _) in enumerate(sites(ast.parse(source), names))]


def mutated_source(source: str, index: int, names=None) -> str:
    tree = ast.parse(source)
    list(sites(tree, names))[index][2]()
    return ast.unparse(tree)


def session(copy: str, tests: list[str]) -> None:
    os.setsid()
    os.chdir(copy)
    sys.path.insert(0, copy)
    sys.argv = ["pytest"]
    for key in [k for k in os.environ if k.startswith("GITHUB_")]:
        del os.environ[key]
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    quiet = os.open(Path(copy) / ".output", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    os.dup2(quiet, 1)
    os.dup2(quiet, 2)
    import pytest
    code = pytest.main(["-x", "-q", "-p", "no:cacheprovider", f"--basetemp={Path(copy) / '.basetemp'}", *tests])
    Path(copy, ".exit").write_text(str(int(code)))


def run_tests(copy: Path, tests: list[str], timeout: float) -> int | None:
    result = copy / ".exit"
    result.unlink(missing_ok=True)
    process = FORK.Process(target=session, args=(str(copy), tests))
    process.start()
    process.join(timeout)
    timed_out = process.exitcode is None
    if timed_out:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            process.kill()
        process.join()
    if result.exists():
        return int(result.read_text())
    return None if timed_out else -1


def drop_compiled(path: Path) -> None:
    Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)


def outcome(code: int | None) -> str:
    if code is None:
        return "timeout"
    if code == 0:
        return "survived"
    return "killed" if code in (1, 2) else "error"


def run(root: Path, file: str, tests: list[str], chosen: list[dict], names, workers: int,
        slots: threading.Semaphore) -> tuple[list[dict], float]:
    source = (root / file).read_text(encoding="utf-8")
    spent, killers = [], []

    def timed(copy: Path, limit: float) -> int | None:
        with slots:
            started = time.monotonic()
            code = run_tests(copy, tests, limit)
            spent.append(time.monotonic() - started)
        return code

    os.environ["PYTHONHASHSEED"] = "0"
    FORK.set_forkserver_preload(PRELOAD)
    with tempfile.TemporaryDirectory() as scratch:
        copies = queue.Queue()
        for number in range(min(workers, max(len(chosen), 1))):
            copy = Path(scratch) / str(number)
            shutil.copytree(root, copy, ignore=IGNORE, symlinks=True)
            copies.put(copy)
        first = copies.get()
        (first / file).write_text(ast.unparse(ast.parse(source)), encoding="utf-8")
        code = timed(first, 240)
        if code != 0:
            raise SystemExit(f"baseline failed for {file} with exit {code}")
        limit = max(20.0, 4 * spent[0])
        copies.put(first)

        def one(mutant):
            copy = copies.get()
            try:
                (copy / file).write_text(mutated_source(source, mutant["index"], names), encoding="utf-8")
                drop_compiled(copy / file)
                code = timed(copy, limit)
                detail = (copy / ".output").read_text(errors="replace")[-600:] if outcome(code) == "error" else ""
                found = re.search(r"^(?:FAILED|ERROR) (tests/[\w/]+\.py)", (copy / ".output").read_text(errors="replace"), re.M)
                killers.append((found[1] if found else "none", mutant["text"][:90], mutant["change"]))
                return dict(mutant, outcome=outcome(code), code=code, detail=detail)
            finally:
                copies.put(copy)

        with ThreadPoolExecutor(max_workers=copies.qsize()) as pool:
            done = list(pool.map(one, chosen)), sum(spent)
        counts = {test: sum(k[0] == test for k in killers) for test in [*tests, "none"]}
        print(f"MEASURE {file} baseline {spent[0]:.1f}s each {sum(spent[1:]) / max(len(chosen), 1):.2f}s {counts}")
        late = [k for k in killers if k[0] not in (tests[0], "none")]
        for test, text, change in late if len(late) < 45 else []:
            print(f"LATE {file} {test} | {text} | {change}")
        return done


def changed_lines(diff: str) -> set[int]:
    lines = set()
    for start, count in re.findall(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.M):
        first, size = int(start), int(count or 1)
        lines.update(range(first, first + size) if size else (first, first + 1))
    return lines


def on_lines(chosen: list[dict], lines: set[int]) -> list[dict]:
    return [m for m in chosen if lines.intersection(range(m["line"], m["end"] + 1))]


def needs_full(changed_files: list[str], tests: list[str]) -> bool:
    return any(f.startswith("tests/mutation/") or f == ".github/workflows/ci.yml" or f in tests
               for f in changed_files)


def unexcused(results: list[dict], file: str, allow: list[dict]) -> list[dict]:
    spare = [(a["line"], a["change"]) for a in allow if a["file"] == file and a["reason"]]
    live = []
    for mutant in results:
        key = (mutant["text"], mutant["change"])
        if mutant["outcome"] == "survived" and key in spare:
            spare.remove(key)
        else:
            live.append(mutant)
    return live


def judge(results: list[dict], file: str, allow: list[dict], minimum: float, full: bool) -> tuple[bool, str]:
    live = unexcused(results, file, allow)
    count = {name: sum(m["outcome"] == name for m in live) for name in ("killed", "survived", "timeout", "error")}
    total = len(live)
    detected = count["killed"] + count["timeout"]
    score = 100 * detected / total if total else 100.0
    passed = score >= minimum and not count["error"]
    report = [f"{file} ({'all' if full else 'changed lines'}): {total} mutants, {count['killed']} killed, "
              f"{count['survived']} survived, {count['timeout']} timeout, {count['error']} error, "
              f"{len(results) - total} equivalent, score {score:.1f}%, minimum {minimum}%"]
    report += [f"{m['outcome']}: {file}:{m['line']}  {m['change']}  | {m['text']}"
               for m in live if m["outcome"] != "killed"]
    report += [f"exit {m['code']}: {m['detail']}" for m in live if m["outcome"] == "error" and "code" in m]
    return passed, "\n".join(report)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def check(target: dict, allow: list[dict], base: str | None, changed: list[str], workers: int,
          slots: threading.Semaphore) -> tuple[bool, str, float] | None:
    file, tests, names = target["file"], target["tests"], target.get("names")
    full = not base or needs_full(changed, tests)
    if not full and file not in changed:
        return None
    chosen = mutants((ROOT / file).read_text(encoding="utf-8"), names)
    if not full:
        chosen = on_lines(chosen, changed_lines(git("diff", "-U0", base, "HEAD", "--", file)))
    if not chosen:
        return None
    try:
        results, spent = run(ROOT, file, tests, chosen, names, workers, slots)
    except SystemExit as error:
        return False, str(error), 0
    return *judge(results, file, allow, target["minimum"], full), spent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args(argv)
    targets = json.loads((HERE / "targets.json").read_text(encoding="utf-8"))
    allow = json.loads((HERE / "allow.json").read_text(encoding="utf-8"))
    changed = git("diff", "--name-only", args.base, "HEAD").split("\n") if args.base else []
    lines, ran, failed = [], 0, 0
    slots = threading.Semaphore(args.workers)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        verdicts = pool.map(lambda target: check(target, allow, args.base, changed, args.workers, slots), targets.values())
        for name, verdict in zip(targets, verdicts):
            if verdict is None:
                line = f"SKIP {name}: nothing relevant changed"
            else:
                passed, report, spent = verdict
                ran += 1
                failed += not passed
                line = f"{'PASS' if passed else 'FAIL'} {name} ({spent:.0f}s of tests): {report}"
            print(line, flush=True)
            lines.append(line)
    print("MEASURE cpu " + "".join(sorted({v for v in Path("/proc/cpuinfo").read_text().splitlines() if "CPU part" in v})))
    lines.append(f"mutation: {ran} targets run, {failed} failed" if ran else "mutation: skipped, nothing relevant changed")
    print(lines[-1])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("```\n" + "\n".join(lines) + "\n```\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
