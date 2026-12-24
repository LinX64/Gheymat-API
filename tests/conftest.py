import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
MERGE_CHECK = ROOT / "tests" / "mutation" / "mutate.py"
MIN_FILE_COVERAGE = 90
MIN_MERGE_CHECK_COVERAGE = 80

_skipped = []


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    lookup = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        if host in ("127.0.0.1", "localhost"):
            return lookup(host, *args, **kwargs)
        raise OSError(f"tests may not reach the network: {host}")

    monkeypatch.setattr(socket, "getaddrinfo", local_only)


@pytest.fixture(autouse=True)
def fresh_feed_state(monkeypatch):
    if publish := sys.modules.get("feed_publish"):
        for name, value in {"SEALER": None, "PLAIN_ALSO": True, "_DIST_ROOT": None}.items():
            monkeypatch.setattr(publish, name, value)
    if sources := sys.modules.get("feed_sources"):
        monkeypatch.setattr(sources, "_LIVE_STATE", sources.live_guard.new_state())
        monkeypatch.setattr(sources, "_LIVE_RUN", {"outcome": None, "kind": None})


def pytest_runtest_logreport(report):
    if report.skipped:
        _skipped.append(report.nodeid)


def file_shares(cov, files):
    for file in files:
        _, lines, _, missing, _ = cov.analysis2(str(file))
        yield 100 * (len(lines) - len(missing)) / len(lines) if lines else 100, file


def thin_files(shares, root, minimum):
    return [f"{file.relative_to(root).as_posix()} {share:.1f}%" for share, file in shares if share < minimum]


def source_files(root):
    return sorted(path for path in root.rglob("*.py") if "node_modules" not in path.parts)


def measured_coverage(config):
    if hasattr(config, "workerinput") or not config.getoption("cov_source", None):
        return None
    return config.pluginmanager.get_plugin("_cov").cov_controller.cov


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    cov = measured_coverage(session.config)
    if cov is not None and session.exitstatus == 0:
        shares = sorted(file_shares(cov, source_files(TOOLS)))
        share, file = shares[0]
        print(f"\nLowest line coverage: tools/{file.relative_to(TOOLS).as_posix()} {share:.1f}%")
        thin = thin_files(shares, TOOLS, MIN_FILE_COVERAGE)
        print(f"\nLine coverage of each file is at least {MIN_FILE_COVERAGE}%" if not thin
              else f"\nFiles under {MIN_FILE_COVERAGE}% line coverage: " + ", ".join(thin))
        share, file = next(file_shares(cov, [MERGE_CHECK]))
        print(f"\nLine coverage of {file.relative_to(ROOT).as_posix()}: {share:.1f}%, minimum {MIN_MERGE_CHECK_COVERAGE}%")
        if thin or thin_files([(share, file)], ROOT, MIN_MERGE_CHECK_COVERAGE):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if _skipped and session.exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        print("\nSkipped tests are not allowed: " + ", ".join(_skipped))
