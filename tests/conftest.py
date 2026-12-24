import socket
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
MIN_FILE_COVERAGE = 90

_skipped = []


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    lookup = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        if host in ("127.0.0.1", "localhost"):
            return lookup(host, *args, **kwargs)
        raise OSError(f"tests may not reach the network: {host}")

    monkeypatch.setattr(socket, "getaddrinfo", local_only)


def pytest_runtest_logreport(report):
    if report.skipped:
        _skipped.append(report.nodeid)


def thin_files(cov, files, minimum):
    thin = []
    for file in files:
        _, lines, _, missing, _ = cov.analysis2(str(file))
        share = 100 * (len(lines) - len(missing)) / len(lines) if lines else 100
        if share < minimum:
            thin.append(f"{file.name} {share:.1f}%")
    return thin


def measured_coverage(config):
    plugin = config.pluginmanager.get_plugin("_cov")
    if hasattr(config, "workerinput") or plugin is None or plugin.cov_controller is None:
        return None
    return plugin.cov_controller.cov


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    cov = measured_coverage(session.config)
    if cov is not None and session.exitstatus == 0:
        thin = thin_files(cov, sorted(TOOLS.glob("*.py")), MIN_FILE_COVERAGE)
        print(f"\nLine coverage of each file is at least {MIN_FILE_COVERAGE}%" if not thin
              else f"\nFiles under {MIN_FILE_COVERAGE}% line coverage: " + ", ".join(thin))
        if thin:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if _skipped and session.exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        print("\nSkipped tests are not allowed: " + ", ".join(_skipped))
