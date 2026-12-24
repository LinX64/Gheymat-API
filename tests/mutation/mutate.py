from __future__ import annotations

import argparse
import ast
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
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


def run_tests(copy: Path, tests: list[str], timeout: float) -> int | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0")
    command = [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider",
               f"--basetemp={copy / '.basetemp'}", *tests]
    process = subprocess.Popen(command, cwd=copy, env=env, start_new_session=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return None


def outcome(code: int | None) -> str:
    if code is None:
        return "timeout"
    if code == 0:
        return "survived"
    return "killed" if code in (1, 2) else "error"


def run(root: Path, file: str, tests: list[str], chosen: list[dict], names=None, workers: int = 1) -> list[dict]:
    source = (root / file).read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as scratch:
        copies = queue.Queue()
        for number in range(min(workers, max(len(chosen), 1))):
            copy = Path(scratch) / str(number)
            shutil.copytree(root, copy, ignore=IGNORE, symlinks=True)
            copies.put(copy)
        first = copies.get()
        (first / file).write_text(ast.unparse(ast.parse(source)), encoding="utf-8")
        started = time.monotonic()
        code = run_tests(first, tests, 240)
        if code != 0:
            raise SystemExit(f"baseline failed for {file} with exit {code}")
        limit = max(20.0, 4 * (time.monotonic() - started))
        copies.put(first)

        def one(mutant):
            copy = copies.get()
            try:
                (copy / file).write_text(mutated_source(source, mutant["index"], names), encoding="utf-8")
                return dict(mutant, outcome=outcome(run_tests(copy, tests, limit)))
            finally:
                copies.put(copy)

        with ThreadPoolExecutor(max_workers=copies.qsize()) as pool:
            return list(pool.map(one, chosen))


def changed_lines(diff: str) -> set[int]:
    lines = set()
    for start, count in re.findall(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.M):
        first, size = int(start), int(count or 1)
        lines.update(range(first, first + size) if size else (first, first + 1))
    return lines


def on_lines(chosen: list[dict], lines: set[int]) -> list[dict]:
    return [m for m in chosen if lines.intersection(range(m["line"], m["end"] + 1))]


def needs_full(changed_files: list[str], tests: list[str]) -> bool:
    return any(f.startswith("tests/mutation/") or f == ".github/workflows/mutation.yml" or f in tests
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
    return passed, "\n".join(report)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("target")
    parser.add_argument("--base")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args(argv)
    target = json.loads((HERE / "targets.json").read_text(encoding="utf-8"))[args.target]
    allow = json.loads((HERE / "allow.json").read_text(encoding="utf-8"))
    file, tests, names = target["file"], target["tests"], target.get("names")
    chosen = mutants((ROOT / file).read_text(encoding="utf-8"), names)
    full = not args.base or needs_full(git("diff", "--name-only", args.base, "HEAD").split("\n"), tests)
    if not full:
        chosen = on_lines(chosen, changed_lines(git("diff", "-U0", args.base, "HEAD", "--", file)))
    if not chosen:
        print(f"{file}: 0 mutants on changed lines")
        return 0
    passed, report = judge(run(ROOT, file, tests, chosen, names, args.workers), file, allow, target["minimum"], full)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"```\n{report}\n```\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
