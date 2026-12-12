import base64
import json
import pathlib
import sys

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))

import fcm_hint

SECRET = "sa-SECRET-json"
LIVE = {"FCM_SERVICE_ACCOUNT": SECRET, "FCM_HINT_DRY_RUN": "0"}


def health(fingerprint="aaa", seq=100):
    return {"fingerprint": fingerprint, "seq": seq}


class Posts:
    def __init__(self, fail=False, status=None):
        self.calls = []
        self.fail = fail
        self.status = status

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.fail:
            error = RuntimeError("boom")
            if self.status:
                error.response = type("Response", (), {"status_code": self.status})()
            raise error
        return self

    def raise_for_status(self):
        pass

    def json(self):
        return {"access_token": "t"}


def live(monkeypatch, post, state, hl, environ=LIVE):
    monkeypatch.setattr(fcm_hint, "_assertion", lambda account, now: "jwt")
    environ = dict(environ, FCM_SERVICE_ACCOUNT=json.dumps({"project_id": "p"}))
    lines = []
    status = fcm_hint.run(environ, "dist", str(state), log=lines.append, load_health=lambda d: hl, now=1000, post=post)
    return status, lines


def unb64(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def test_payload_shape():
    body = fcm_hint.build_body(42, 1000)["message"]
    assert body["topic"] == "rates"
    assert body["data"] == {"seq": "42"}
    assert "notification" not in body
    assert body["android"] == {"priority": "normal", "ttl": "120s", "collapse_key": "rates"}
    assert body["apns"]["headers"]["apns-expiration"] == "1120"
    assert body["apns"]["headers"]["apns-collapse-id"] == "rates"
    assert body["apns"]["payload"] == {"aps": {"content-available": 1}}


def test_jwt_claims_and_rs256_signature():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    account = {"client_email": "svc@p.iam.gserviceaccount.com", "private_key": pem}
    head, claims, signature = fcm_hint._assertion(account, 5000).split(".")
    assert json.loads(unb64(head)) == {"alg": "RS256", "typ": "JWT"}
    data = json.loads(unb64(claims))
    assert data == {
        "iss": "svc@p.iam.gserviceaccount.com",
        "scope": "https://www.googleapis.com/auth/firebase.messaging",
        "aud": "https://oauth2.googleapis.com/token",
        "iat": 5000,
        "exp": 8600,
    }
    key.public_key().verify(unb64(signature), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())


def test_hash_ignores_seq():
    assert fcm_hint.rates_hash(health(seq=1)) == fcm_hint.rates_hash(health(seq=2))


def test_sends_once_per_hash(monkeypatch, tmp_path):
    post = Posts()
    assert live(monkeypatch, post, tmp_path, health("a", 1))[0] == "sent"
    assert live(monkeypatch, post, tmp_path, health("a", 2))[0] == "same"
    assert live(monkeypatch, post, tmp_path, health("b", 3))[0] == "sent"
    sends = [c for c in post.calls if c[0].endswith("messages:send")]
    assert len(sends) == 2
    assert sends[0][1]["json"]["message"]["data"] == {"seq": "1"}


@pytest.mark.parametrize("value,dry", [(None, True), ("1", True), ("true", True), ("", True), ("0", False), ("false", False), (" Off ", False), ("no", False)])
def test_dry_var_parsing(value, dry):
    environ = {} if value is None else {"FCM_HINT_DRY_RUN": value}
    assert fcm_hint.is_dry(environ) is dry


def test_dry_run_default_logs_body_and_sends_nothing(monkeypatch, tmp_path):
    post = Posts()
    monkeypatch.setattr(fcm_hint, "_post", post)
    lines = []
    status = fcm_hint.run({"FCM_SERVICE_ACCOUNT": SECRET}, "dist", str(tmp_path), log=lines.append,
                          load_health=lambda d: health())
    assert status == "dry"
    assert post.calls == []
    assert any('"topic": "rates"' in line for line in lines)
    assert all(SECRET not in line for line in lines)


def test_missing_secret_skips_without_loading_or_state(monkeypatch, tmp_path):
    post = Posts()
    monkeypatch.setattr(fcm_hint, "_post", post)
    loaded = []
    lines = []
    for flag in ("0", "1"):
        status = fcm_hint.run({"FCM_HINT_DRY_RUN": flag}, "dist", str(tmp_path), log=lines.append,
                              load_health=lambda d: loaded.append(d) or health())
        assert status == "skipped"
    assert post.calls == []
    assert loaded == []
    assert all("topic" not in line for line in lines)
    assert not (tmp_path / fcm_hint.STATE_FILE).exists()


def test_empty_state_dir_skips_before_loading():
    loaded = []
    status = fcm_hint.run(LIVE, "dist", "", log=lambda line: None, load_health=lambda d: loaded.append(d))
    assert status == "skipped"
    assert loaded == []


def test_failure_swallowed_and_state_unchanged(monkeypatch, tmp_path):
    status, lines = live(monkeypatch, Posts(fail=True), tmp_path, health("a"))
    assert status == "failed"
    assert any("::warning::" in line for line in lines)
    assert not (tmp_path / fcm_hint.STATE_FILE).exists()
    assert live(monkeypatch, Posts(), tmp_path, health("a"))[0] == "sent"


def test_failure_log_has_status_code_only(monkeypatch, tmp_path):
    status, lines = live(monkeypatch, Posts(fail=True, status=403), tmp_path, health("a"))
    assert status == "failed"
    assert lines == ["::warning::fcm-hint: failed (RuntimeError, http 403)"]


def test_post_uses_connect_and_read_timeouts(monkeypatch):
    import requests

    seen = {}
    monkeypatch.setattr(requests, "post", lambda url, **kwargs: seen.update(kwargs))
    fcm_hint._post("u", data={})
    assert seen["timeout"] == (3, 5)


def test_missing_health_skipped(tmp_path):
    status = fcm_hint.run(LIVE, "dist", str(tmp_path), log=lambda line: None, load_health=lambda d: None)
    assert status == "skipped"


def test_loader_error_swallowed(tmp_path):
    def broken(d):
        raise SystemExit("bad keys")

    assert fcm_hint.run(LIVE, "dist", str(tmp_path), log=lambda line: None, load_health=broken) == "failed"
