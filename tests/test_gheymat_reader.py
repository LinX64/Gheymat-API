import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import accuracy_report
import gheymat_reader
import gheymat_seal
import gheymat_snapshot
import live_notify
import telegram_rates
import verify_sealed
import weekly_shadow

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = bytes(range(32))
OWNER = gheymat_seal.Ed25519PrivateKey.from_private_bytes(bytes(32))
STRANGER = gheymat_seal.Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
DAILY = {"codes": {"usd": {"2026-11-01": 1}}}


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", gheymat_seal.b64(PAYLOAD))
    monkeypatch.delenv("GHEYMAT_SIGNING_KEY", raising=False)
    monkeypatch.setattr(verify_sealed, "PUBLIC_KEY_B64", gheymat_seal.b64(OWNER.public_key().public_bytes_raw()))


def put(folder, signer, kid=gheymat_seal.DEFAULT_KID, logical="v1/daily.json", doc=DAILY):
    sealer = gheymat_seal.Sealer(PAYLOAD, signer, kid)
    path = folder / sealer.opaque_path(logical)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sealer.seal(logical, doc)))


def clone_of(signer):
    def run(argv, **kwargs):
        put(Path(argv[-1]), signer)
        return subprocess.CompletedProcess(argv, 0)
    return run


@pytest.mark.parametrize("signer,expected", [(OWNER, DAILY), (STRANGER, None)], ids=["pinned", "bad-signature"])
def test_the_weekly_and_learner_history_checks_the_pinned_signature(tmp_path, signer, expected):
    put(tmp_path / "dist", signer)
    assert weekly_shadow.published_daily() == expected


@pytest.mark.parametrize("signer,expected", [(OWNER, DAILY), (STRANGER, None)], ids=["pinned", "bad-signature"])
def test_the_report_history_checks_the_pinned_signature(monkeypatch, tmp_path, signer, expected):
    monkeypatch.setattr(accuracy_report.subprocess, "run", clone_of(signer))
    assert accuracy_report.fetch_daily({"GITHUB_REPOSITORY": "o/r"}, str(tmp_path)) == expected


def test_only_the_current_key_id_is_accepted(tmp_path):
    put(tmp_path / "dist", OWNER, kid=2)
    assert weekly_shadow.published_daily() is None


def test_the_message_step_opens_sealed_prices_without_the_signing_key(monkeypatch, tmp_path):
    latest = {"rates": [{"code": "usd"}], "fetchedAt": "2026-12-09T09:58:00Z"}
    put(tmp_path, OWNER, logical="v1/latest", doc=latest)
    seen = []
    monkeypatch.setattr(live_notify, "run", lambda env, state, rates, *rest, load_doc: seen.append((rates, load_doc("v1/latest"))))
    monkeypatch.setattr(telegram_rates, "run", lambda env, state, rates, now, observed_at: seen.append((rates, observed_at)))
    assert gheymat_snapshot.notify(tmp_path) == 0
    assert seen == [(latest["rates"], latest), (latest["rates"], latest["fetchedAt"])]


def test_no_payload_key_means_no_reader(monkeypatch):
    monkeypatch.delenv("GHEYMAT_PAYLOAD_KEY")
    assert gheymat_reader.Reader.from_env() is None


def test_a_short_payload_key_stops(monkeypatch):
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", gheymat_seal.b64(b"short"))
    with pytest.raises(SystemExit):
        gheymat_reader.Reader.from_env()


def test_only_the_publish_loop_gets_the_signing_secret():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    loop = publish.split("- name: Publish prices\n")[1].split("\n      - name: ")[0]
    assert "secrets.GHEYMAT_SIGNING_KEY" in loop
    assert publish.count("secrets.GHEYMAT_SIGNING_KEY") == 1
    assert "GHEYMAT_SIGNING_KEY" not in (ROOT / ".github/workflows/report.yml").read_text()


def test_a_message_step_that_cannot_read_the_prices_says_so(tmp_path, capsys):
    assert gheymat_snapshot.notify(tmp_path) == 0
    assert capsys.readouterr().out.splitlines() == ["live-notify: failed (TypeError)", "telegram-rates: failed (TypeError)"]
