import base64
import json
import os
import time
from pathlib import Path

TOPIC = "rates"
TTL_SECONDS = 120
STATE_FILE = "fcm-hint.json"
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
TOKEN_URL = "https://oauth2.googleapis.com/token"
FALSY = ("0", "false", "off", "no")


def rates_hash(health):
    value = health.get("fingerprint") if isinstance(health, dict) else None
    return value if isinstance(value, str) and value else None


def build_body(seq, now):
    return {
        "message": {
            "topic": TOPIC,
            "data": {"seq": str(seq)},
            "android": {"priority": "normal", "ttl": f"{TTL_SECONDS}s", "collapse_key": TOPIC},
            "apns": {
                "headers": {
                    "apns-push-type": "background",
                    "apns-priority": "5",
                    "apns-collapse-id": TOPIC,
                    "apns-expiration": str(int(now) + TTL_SECONDS),
                },
                "payload": {"aps": {"content-available": 1}},
            },
        }
    }


def is_dry(environ):
    return str(environ.get("FCM_HINT_DRY_RUN", "1")).strip().lower() not in FALSY


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _assertion(account, now):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64(json.dumps({
        "iss": account["client_email"],
        "scope": SCOPE,
        "aud": TOKEN_URL,
        "iat": int(now),
        "exp": int(now) + 3600,
    }).encode())
    key = serialization.load_pem_private_key(account["private_key"].encode(), password=None)
    signature = key.sign(f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{claims}.{_b64(signature)}"


def _post(url, **kwargs):
    import requests

    return requests.post(url, timeout=(3, 5), **kwargs)


def _deliver(account, body, now, post):
    grant = post(TOKEN_URL, data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": _assertion(account, now),
    })
    grant.raise_for_status()
    url = f"https://fcm.googleapis.com/v1/projects/{account['project_id']}/messages:send"
    reply = post(url, json=body, headers={"Authorization": f"Bearer {grant.json()['access_token']}"})
    reply.raise_for_status()


def _read_state(path):
    try:
        state = json.loads(Path(path).read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(path, state):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(state))
    os.replace(temp, target)


def send(environ, health, state_dir, now=None, post=None, log=print):
    now = time.time() if now is None else now
    digest = rates_hash(health)
    seq = health.get("seq") if isinstance(health, dict) else None
    secret = environ.get("FCM_SERVICE_ACCOUNT", "")
    if digest is None or seq is None or not state_dir or not secret:
        return "skipped"
    path = Path(state_dir) / STATE_FILE
    state = _read_state(path)
    dry = is_dry(environ)
    key = "dry" if dry else "sent"
    if state.get(key) == digest:
        return "same"
    body = build_body(seq, now)
    if dry:
        log(f"fcm-hint: dry run, would send {json.dumps(body, sort_keys=True)}")
        state[key] = digest
        _write_state(path, state)
        return "dry"
    _deliver(json.loads(secret), body, now, post or _post)
    state[key] = digest
    _write_state(path, state)
    return "sent"


def run(environ, dist, state_dir, log=print, load_health=None, now=None, post=None):
    if not state_dir or not environ.get("FCM_SERVICE_ACCOUNT"):
        log("fcm-hint: skipped")
        return "skipped"
    try:
        if load_health is None:
            load_health = _load_health
        health = load_health(Path(dist))
        status = send(environ, health, state_dir, now=now, post=post, log=log)
        log(f"fcm-hint: {status}")
        return status
    except (Exception, SystemExit) as error:
        code = getattr(getattr(error, "response", None), "status_code", None)
        detail = f", http {code}" if code is not None else ""
        log(f"::warning::fcm-hint: failed ({type(error).__name__}{detail})")
        return "failed"


def _load_health(dist):
    import gheymat_seal

    return gheymat_seal.load_published(dist, "health", gheymat_seal.Sealer.from_env())
