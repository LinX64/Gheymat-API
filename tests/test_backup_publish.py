import base64
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import backup_publish as bp
import gheymat_seal
import publish_loop

NOW = 1_800_000_000
PAYLOAD = bytes(range(32))
SIGNING = bytes(range(32, 64))
SEALER = gheymat_seal.Sealer(PAYLOAD, Ed25519PrivateKey.from_private_bytes(SIGNING))
DAILY = {"start": "2012-10-09", "codes": {"usd": {"2026-12-01": [1, 2]}}}


class Reply:
    def __init__(self, status_code, content=b""):
        self.status_code = status_code
        self.content = content


class Site:
    def __init__(self):
        self.docs = {}
        self.fail = {}
        self.asked = []

    def put(self, logical, obj, issued):
        self.docs[SEALER.opaque_path(logical)] = json.dumps(SEALER.seal(logical, obj, issued=issued)).encode()

    def get(self, url, headers=None, timeout=None):
        name = url.removeprefix(bp.SITE + "/")
        self.asked.append(name)
        if name in self.fail:
            if isinstance(self.fail[name], Exception):
                raise self.fail[name]
            return Reply(self.fail[name])
        return Reply(200, self.docs[name]) if name in self.docs else Reply(404)


def save(folder, logical, obj, issued):
    path = Path(folder) / SEALER.opaque_path(logical)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(SEALER.seal(logical, obj, issued=issued)))


def fill_state(folder, issued=NOW - 600):
    (Path(folder) / "archive").mkdir(parents=True)
    (Path(folder) / ".git").mkdir()
    save(folder, bp.LATEST, {"rates": [], "from": "saved"}, issued)
    save(folder, bp.DAILY, DAILY, issued)


class FakeEnv(publish_loop.Env):
    def __init__(self, runs="[]"):
        self.calls = []
        self.envs = {}
        self.timeouts = {}
        self.lines = []
        self.codes = {}
        self.runs = runs
        self.fill = fill_state
        self.seen = None
        self.on_build = lambda: None

    def now(self):
        return NOW

    def sleep(self, seconds):
        pass

    def touch(self, path):
        pass

    def exists(self, path):
        return False

    def remove(self, path):
        self.calls.append("remove")

    def emit(self, line):
        self.lines.append(line)

    def kind(self, argv):
        if argv[0] in ("gh", "git", "npm"):
            return argv[0]
        if argv[0] == publish_loop.WRANGLER:
            return "deploy"
        if argv[1] == publish_loop.VERIFY:
            return "verify_site" if "--site" in argv else "verify"
        return {publish_loop.SNAPSHOT: "build", publish_loop.ASSEMBLE: "assemble"}[argv[1]]

    def run(self, argv, env=None, timeout=None, cwd=None):
        if "--version" in argv:
            return 0, ""
        kind = self.kind(argv)
        self.calls.append(kind)
        self.envs[kind] = env
        self.timeouts[kind] = timeout
        code = self.codes.get(kind, 0)
        if kind == "gh":
            runs = self.runs.pop(0) if isinstance(self.runs, list) else self.runs
            return code, runs
        if kind == "git" and code == 0:
            self.fill("dist")
        if kind == "build":
            latest = Path("dist") / SEALER.opaque_path(bp.LATEST)
            self.seen = gheymat_seal.open_envelope(json.loads(latest.read_text()), PAYLOAD, SEALER.signing_key.public_key(),
                                                   bp.LATEST, max_age=None, max_future=None)
            self.on_build()
        return code, ""


@pytest.fixture(autouse=True)
def secrets(monkeypatch):
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", base64.b64encode(PAYLOAD).decode())
    monkeypatch.setenv("GHEYMAT_SIGNING_KEY", base64.b64encode(SIGNING).decode())
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-token")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "cf-account")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot")
    monkeypatch.setenv("GH_TOKEN", "gh-token")
    monkeypatch.setenv("MARKET_CAPS_KEY", "caps")
    monkeypatch.setenv("GHEYMAT_STATE_DIR", "elsewhere")
    monkeypatch.delenv("GHEYMAT_PAGES", raising=False)
    monkeypatch.delenv("GHEYMAT_ORDER", raising=False)


@pytest.fixture(autouse=True)
def in_temp(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def site():
    site = Site()
    site.put(bp.LATEST, {"rates": [], "from": "live"}, NOW - 100)
    return site


def stamp(age):
    return datetime.fromtimestamp(NOW - age, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def runs(*rows):
    return json.dumps([{"status": status, "createdAt": stamp(age)} for status, age in rows])


def run(env, site, *argv):
    before = os.getcwd()
    code = bp.main(list(argv), env=env, get=site.get)
    assert os.getcwd() == before
    return code


def test_the_default_is_a_dry_run_that_never_installs_or_deploys(site):
    env = FakeEnv()
    assert run(env, site) == 0
    assert env.calls == ["gh", "git", "build", "verify", "assemble", "verify_site"]
    assert env.lines[-1] == "backup: dry run finished, nothing was deployed"


def test_deploy_builds_once_and_checks_again_before_the_upload(site):
    env = FakeEnv()
    assert run(env, site, "--deploy") == 0
    assert env.calls == ["gh", "git", "build", "verify", "assemble", "verify_site", "npm", "gh", "deploy"]
    assert env.timeouts["deploy"] == publish_loop.DEPLOY_CAP


def test_a_failed_upload_is_an_error(site):
    env = FakeEnv()
    env.codes["deploy"] = 1
    assert run(env, site, "--deploy") == 1


def test_the_build_starts_from_the_newer_live_documents(site):
    env = FakeEnv()
    site.put(bp.DAILY, {**DAILY, "from": "live"}, NOW - 900)
    assert run(env, site) == 0
    assert env.seen["from"] == "live"
    assert "backup: 1 documents brought up to date" in env.lines


def test_the_build_never_writes_plain_files_or_sends_messages(site):
    env = FakeEnv()
    run(env, site)
    child = env.envs["build"]
    assert "GHEYMAT_STATE_DIR" not in child
    assert child["GHEYMAT_PLAIN"] == "0"
    assert "TELEGRAM_BOT_TOKEN" not in child and "MARKET_CAPS_KEY" not in child
    assert set(env.envs["gh"]) & publish_loop.SECRETS == {"GH_TOKEN"}
    assert not set(env.envs["git"]) & publish_loop.SECRETS


@pytest.mark.parametrize("rows,code", [
    ([("completed", 60)], 0),
    ([("in_progress", 720)], bp.REFUSED),
    ([("queued", 599)], bp.REFUSED),
    ([("completed", 10), ("pending", 5)], bp.REFUSED),
    ([("queued", 600)], 0),
    ([("pending", 720), ("in_progress", 720)], bp.REFUSED),
    ([("something_new", 720)], bp.REFUSED),
])
def test_an_active_run_stops_the_backup(site, rows, code):
    env = FakeEnv(runs(*rows))
    assert run(env, site) == code
    assert ("git" in env.calls) == (code == 0)


@pytest.mark.parametrize("output,gh_code", [("", 1), ("not json", 0), ('[{"status": "queued"}]', 0), ("[1]", 0)])
def test_an_unknown_run_list_stops_the_backup_unless_allowed(site, output, gh_code, capsys):
    env = FakeEnv(output)
    env.codes["gh"] = gh_code
    assert run(env, site) == bp.REFUSED
    assert "the list of publish runs is unavailable" in capsys.readouterr().err
    env = FakeEnv(output)
    env.codes["gh"] = gh_code
    assert run(env, site, "--allow-unknown-runs") == 0


def test_allowing_an_unknown_list_does_not_allow_an_active_run(site):
    assert run(FakeEnv(runs(("in_progress", 30))), site, "--allow-unknown-runs") == bp.REFUSED


def test_a_run_that_starts_during_the_build_stops_the_upload(site):
    env = FakeEnv([runs(), runs(("in_progress", 5))])
    assert run(env, site, "--deploy") == bp.REFUSED
    assert "deploy" not in env.calls


def test_a_newer_live_feed_during_the_build_stops_the_upload(site, capsys):
    env = FakeEnv()
    env.on_build = lambda: site.put(bp.LATEST, {"rates": []}, NOW)
    assert run(env, site, "--deploy") == bp.REFUSED
    assert "deploy" not in env.calls
    assert "older than the live feed" in capsys.readouterr().err


def test_a_state_older_than_the_live_feed_is_refused(site):
    site.put(bp.LATEST, {"rates": []}, NOW)
    with pytest.raises(bp.Refused, match="older than the live feed"):
        bp.check_age(site.get, SEALER, NOW - 1)
    bp.check_age(site.get, SEALER, NOW)


def without_archive(folder):
    fill_state(folder)
    (Path(folder) / "archive").rmdir()


def without_history(folder):
    fill_state(folder)
    save(folder, bp.DAILY, {"start": "2012-10-09", "codes": {}}, NOW)


def without_prices(folder):
    fill_state(folder)
    (Path(folder) / SEALER.opaque_path(bp.LATEST)).unlink()


@pytest.mark.parametrize("fill", [without_archive, without_history, without_prices, lambda folder: Path(folder).mkdir()])
def test_an_incomplete_state_is_refused(site, fill, capsys):
    env = FakeEnv()
    env.fill = fill
    assert run(env, site) == bp.REFUSED
    assert "build" not in env.calls
    assert "the saved state is missing" in capsys.readouterr().err


def test_a_failed_download_is_refused(site):
    env = FakeEnv()
    env.codes["git"] = 128
    assert run(env, site) == bp.REFUSED
    assert env.calls == ["gh", "git"]


def test_a_saved_folder_can_be_used_and_is_left_alone(site, tmp_path):
    saved = tmp_path / "saved"
    fill_state(saved)
    before = {p: p.read_bytes() for p in saved.rglob("*") if p.is_file()}
    env = FakeEnv()
    assert run(env, site, "--state", str(saved)) == 0
    assert "git" not in env.calls
    assert {p: p.read_bytes() for p in saved.rglob("*") if p.is_file()} == before
    assert run(FakeEnv(), site, "--state", str(tmp_path / "nothing")) == bp.REFUSED


@pytest.mark.parametrize("logical", [bp.LATEST, bp.DAILY])
@pytest.mark.parametrize("failure", [503, OSError("down")])
def test_an_unreachable_live_feed_is_refused(site, logical, failure):
    site.fail[SEALER.opaque_path(logical)] = failure
    env = FakeEnv()
    assert run(env, site) == bp.REFUSED
    assert "build" not in env.calls


@pytest.mark.parametrize("logical", [bp.LATEST, bp.DAILY])
@pytest.mark.parametrize("content", [b"<html>busy</html>", b"\xff\xfe", b"{}", b""])
def test_a_live_document_that_cannot_be_opened_is_refused(site, logical, content, capsys):
    site.docs[SEALER.opaque_path(logical)] = content
    env = FakeEnv()
    assert run(env, site, "--deploy") == bp.REFUSED
    assert "build" not in env.calls
    assert "a live document cannot be opened" in capsys.readouterr().err


def test_a_live_feed_without_prices_is_refused(site):
    site.docs.clear()
    assert run(FakeEnv(), site) == bp.REFUSED


@pytest.mark.parametrize("step", ["build", "verify", "assemble", "verify_site", "npm"])
def test_a_failed_step_never_reaches_the_upload(site, step):
    env = FakeEnv()
    env.codes[step] = 1
    assert run(env, site, "--deploy") == bp.REFUSED
    assert "deploy" not in env.calls


@pytest.mark.parametrize("name,argv,code", [
    ("GHEYMAT_SIGNING_KEY", (), bp.REFUSED),
    ("CLOUDFLARE_API_TOKEN", ("--deploy",), bp.REFUSED),
    ("CLOUDFLARE_API_TOKEN", (), 0),
])
def test_missing_secrets_are_named_and_refused(site, monkeypatch, capsys, name, argv, code):
    monkeypatch.delenv(name)
    env = FakeEnv()
    assert run(env, site, *argv) == code
    if code:
        assert env.calls == []
        assert f"not set: {name}" in capsys.readouterr().err


def test_the_real_session_is_only_made_when_none_is_given(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "Session", lambda: Site())
    assert bp.main([], env=FakeEnv()) == bp.REFUSED
