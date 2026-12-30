from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path

from gheymat_seal import Sealer, load_published
from values import flag_icon

PRIVACY_HTML = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Gheymat Privacy Policy</title>
<style>body{font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 20px;color:#111}
h1{font-size:28px}h2{font-size:18px;margin-top:28px}p,li{color:#333}footer{margin-top:48px;color:#777;font-size:13px}</style>
<h1>Gheymat Privacy Policy</h1>
<p>Last updated: 2026-11-08</p>
<p>Gheymat is an app for iPhone, Apple Watch and Android that shows Iranian free-market currency, gold and crypto
prices. This policy covers the Gheymat app on every platform, including its widgets.</p>
<h2>Data we collect</h2>
<p><strong>None.</strong> Gheymat has no user accounts, no sign-in, no analytics SDK, no advertising SDK, and no
crash-reporting SDK. The app does not know who you are and cannot identify you.</p>
<h2>Data stored on your device</h2>
<p>Your favourites, your chosen list/grid layout, your appearance and price-unit settings, your price alerts, and a
local cache of the latest prices are stored only in the app's local storage on your device. Home-screen widgets and
the Apple Watch app read the same on-device data. This data never leaves your device and is not visible to us.</p>
<h2>Notifications and permissions</h2>
<p>Price alerts are checked on your device and shown as local notifications; your alerts are never sent anywhere.
On Android the app asks for the notifications permission only when you create your first alert, and uses internet
access only to fetch prices.</p>
<h2>Network requests</h2>
<p>The app fetches currency, gold and crypto prices from Gheymat's own data feed. These requests carry no
account identifier, advertising identifier, or other data that identifies you. Standard network metadata (such
as your IP address) is visible to the hosting infrastructure the way it is for any web request, and is not
logged or retained by us in a way that is linked to you.</p>
<h2>Price data source</h2>
<p>Prices come from public Iranian market data. Gheymat is an independent app and is not affiliated with, endorsed
by, or operated by any market or exchange.</p>
<h2>Children</h2>
<p>Gheymat is not directed at children and does not knowingly collect data from anyone, including children,
because it does not collect data from anyone.</p>
<h2>Changes</h2>
<p>If this policy changes, the date above will change. Material changes will be reflected in the app's release
notes.</p>
<h2>Contact</h2>
<p>Questions about this policy: <a href="mailto:mohsen.rezaniaa75@gmail.com">mohsen.rezaniaa75@gmail.com</a></p>
<footer><a href="support.html">Support</a></footer>
"""

SUPPORT_HTML = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Gheymat Support</title>
<style>body{font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 20px;color:#111}
h1{font-size:28px}h2{font-size:18px;margin-top:28px}p,li{color:#333}footer{margin-top:48px;color:#777;font-size:13px}</style>
<h1>Gheymat Support</h1>
<h2>Contact</h2>
<p>For help, feedback or bug reports: <a href="mailto:mohsen.rezaniaa75@gmail.com">mohsen.rezaniaa75@gmail.com</a></p>
<h2>Prices look stale or wrong</h2>
<p>Gheymat shows a freshness indicator at the top of the Prices screen. The upstream market data updates on its
own schedule and is not always live by the second; the app shows exactly when it last updated. If it has been
stuck for a long time, pull down on the Prices screen to refresh, or check your internet connection.</p>
<h2>Is this financial advice?</h2>
<p>No. Gheymat shows market prices and a simple trend line computed from recent history. Nothing in the app is
financial advice, and the trend estimate is not a prediction you should rely on for financial decisions.</p>
<h2>Why can't I see 40 years of history for gold or coins?</h2>
<p>Daily history going back to 2018 is available for currencies. Gold, coins and crypto currently only have the
history the app itself has collected since you started using it; older daily history for those is on our
roadmap.</p>
<footer><a href="privacy.html">Privacy Policy</a></footer>
"""

SEALER = None
PLAIN_ALSO = True


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write(path: Path, obj) -> None:
    try:
        _write_document(path, obj)
    except ValueError as e:
        if path.name == "latest":
            raise
        print(f"document {path.parent.name}/{path.name} skipped ({type(e).__name__})", file=sys.stderr)


def _write_document(path: Path, obj) -> None:
    plain = envelope = None
    if PLAIN_ALSO or SEALER is None:
        plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if SEALER is not None:
        root = _dist_root(path)
        logical = path.relative_to(root).as_posix()
        sealed = root / SEALER.opaque_path(logical)
        envelope = json.dumps(SEALER.seal(logical, obj), separators=(",", ":"))
    if plain is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, plain)
    elif path.exists():
        path.unlink()
    if envelope is not None:
        sealed.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(sealed, envelope)


_DIST_ROOT: Path | None = None


def _dist_root(path: Path) -> Path:
    if _DIST_ROOT is not None:
        return _DIST_ROOT
    for parent in path.parents:
        if parent.name == "v1":
            return parent.parent
    return path.parent


def _reader(out: Path):
    return lambda logical: load_published(out, logical, SEALER)


def _writer(out: Path):
    return lambda logical, obj: write(out / logical, obj)


def load_previous(out: Path) -> tuple[dict | None, dict]:
    previous, last_rows = None, {}
    with contextlib.suppress(Exception):
        previous = load_published(out, "v1/latest", SEALER)
        last_rows = {r["code"]: r for r in previous["rates"]}
        for r in last_rows.values():
            r["icon"] = flag_icon(r.get("flag"))
    return previous, last_rows


def write_pages(out: Path) -> None:
    try:
        import gheymat_messages
        gheymat_messages.publish(_writer(out))
    except Exception as e:
        print(f"messages: skipped: {type(e).__name__}")
    (out / "privacy.html").write_text(PRIVACY_HTML, encoding="utf-8")
    (out / "support.html").write_text(SUPPORT_HTML, encoding="utf-8")


def _open_output(out: Path) -> None:
    global SEALER, PLAIN_ALSO, _DIST_ROOT
    _DIST_ROOT = out
    SEALER = Sealer.from_env()
    PLAIN_ALSO = os.environ.get("GHEYMAT_PLAIN", "1") == "1"
    print("sealed channel:", "on" if SEALER else "off (no keys)", "| plain files:", "on" if PLAIN_ALSO or SEALER is None else "off")
