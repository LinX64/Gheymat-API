import socket

import pytest

_skipped = []


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(host, *args, **kwargs):
        raise OSError(f"tests may not reach the network: {host}")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def pytest_runtest_logreport(report):
    if report.skipped:
        _skipped.append(report.nodeid)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    if _skipped and session.exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        print("\nSkipped tests are not allowed: " + ", ".join(_skipped))
