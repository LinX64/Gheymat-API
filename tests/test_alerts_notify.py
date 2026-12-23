import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import live_notify as ln

ENV = {"LIVE_NOTIFY_SECRET": "s3cret-value", "GHEYMAT_SERVER_ALERTS": "on"}


class Resp:
    status_code = 200


def latest(_dist):
    return {
        "fetchedAt": "2026-11-18T10:00:05Z",
        "rates": [{"code": f"c{i:02d}", "sell": 100 + i} for i in range(30)] + [{"code": "empty", "sell": None}],
    }


def go(env):
    calls = []
    ok = ln.run_alerts(env, "dist", 1_795_000_000, log=lambda line: None,
                       post=lambda url, **kw: calls.append((url, kw)) or Resp(), load_latest=latest)
    return ok, calls


def test_switch_off_sends_nothing():
    for env in ({"LIVE_NOTIFY_SECRET": "s"}, {**ENV, "GHEYMAT_SERVER_ALERTS": "off"}, {"GHEYMAT_SERVER_ALERTS": "on"}):
        ok, calls = go(env)
        assert not ok and calls == []


def test_posts_every_priced_code_with_the_first_read_time():
    ok, calls = go(ENV)
    assert ok
    url, kw = calls[0]
    assert url.endswith("/v1/live/alerts/notify")
    assert len(kw["json"]["rates"]) == 30
    assert kw["json"]["asOf"] == "2026-11-18T10:00:05Z"
    assert kw["json"]["readAt"] == "2026-11-18T11:06:40Z"


def test_a_broken_snapshot_never_raises():
    assert ln.run_alerts(ENV, "dist", 0, log=lambda line: None, load_latest=lambda _: None) is False
