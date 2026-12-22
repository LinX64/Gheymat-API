from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import socket
import struct
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests

CACHE_FILE = "news_icons.json"
HIT_TTL = timedelta(days=7)
MISS_TTL = timedelta(days=1)
MAX_ICON_BYTES = 8 * 1024
MAX_PAGE_BYTES = 200_000
MAX_SIDE = 512
MAX_REDIRECTS = 3
MAX_LINKS = 3
MAX_NEW_PER_RUN = 8
MAX_CACHED = 200
HOST_SECONDS = 6.0
RUN_SECONDS = 15.0
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
USER_AGENT = "Mozilla/5.0 (compatible; PriceFeedBot/1.0)"


def host_of(url) -> str | None:
    try:
        return urlsplit(url).hostname or None
    except (ValueError, TypeError, AttributeError):
        return None


def key_of(url) -> str | None:
    host = host_of(url)
    return hashlib.sha256(host.encode("utf-8")).hexdigest()[:12] if host else None


def resolve_host(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


class PinnedAdapter(requests.adapters.HTTPAdapter):
    def __init__(self, address: str):
        self.address = address
        super().__init__()

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host, pool = super().build_connection_pool_key_attributes(request, verify, cert)
        pool.update(server_hostname=host["host"], assert_hostname=host["host"])
        return {**host, "host": self.address}, pool


def public_address(url: str, resolve) -> str | None:
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
            return None
        addresses = [ipaddress.ip_address(a) for a in resolve(parts.hostname)]
    except (OSError, ValueError, TypeError, UnicodeError):
        return None
    if not addresses or not all(a.is_global and not a.is_multicast for a in addresses):
        return None
    return str(min(addresses, key=lambda a: a.version))


def download(url: str, http, resolve, clock, deadline: float, cap: int, truncate: bool = False):
    for _ in range(MAX_REDIRECTS + 1):
        address = None if clock() > deadline else public_address(url, resolve)
        if address is None:
            return None
        http.mount("https://", PinnedAdapter(address))
        headers = {"User-Agent": USER_AGENT, "Host": urlsplit(requests.Request("GET", url).prepare().url).hostname}
        resp = http.get(url, headers=headers, timeout=(3, 4), stream=True, allow_redirects=False)
        try:
            if resp.status_code in (301, 302, 303, 307, 308):
                url = urljoin(url, resp.headers.get("location") or "")
                continue
            if resp.status_code != 200:
                return None
            body = b""
            for chunk in resp.iter_content(chunk_size=4096):
                body += chunk
                if len(body) > cap or clock() > deadline:
                    if not truncate:
                        return None
                    break
            return body, (resp.headers.get("content-type") or "").split(";")[0].strip().lower(), url
        finally:
            resp.close()
    return None


def small_png(got) -> bytes | None:
    if got is None:
        return None
    body, kind, _ = got
    if kind != "image/png" or not body.startswith(PNG_MAGIC) or len(body) < 24 or body[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", body[16:24])
    return body if 0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE else None


class IconLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        attr = {k: v or "" for k, v in attrs}
        rel = attr.get("rel", "").lower().split()
        if tag != "link" or not attr.get("href") or not {"icon", "apple-touch-icon"} & set(rel):
            return
        side = attr.get("sizes", "").lower().split("x")[0]
        size = int(side) if side.isdigit() else 64
        self.found.append((abs(size - 64), attr["href"]))


def fetch_icon(host: str, http=None, resolve=resolve_host, clock=time.monotonic) -> bytes | None:
    if http is None:
        http = requests.Session()
        http.trust_env = False
    deadline = clock() + HOST_SECONDS
    home = f"https://{host}/"

    def attempt(url, cap=MAX_ICON_BYTES, truncate=False):
        try:
            return download(url, http, resolve, clock, deadline, cap, truncate)
        except (requests.RequestException, ValueError, OSError):
            return None

    def linked():
        page = attempt(home, MAX_PAGE_BYTES, truncate=True)
        if page is None or page[1] != "text/html":
            return []
        parser = IconLinks()
        parser.feed(page[0].decode("utf-8", "replace"))
        return [urljoin(page[2], href) for _, href in sorted(parser.found, key=lambda f: f[0])[:MAX_LINKS]]

    for candidates in (lambda: [home + "favicon.ico", home + "favicon.png"], linked,
                       lambda: [home + "apple-touch-icon.png"]):
        for url in candidates():
            body = small_png(attempt(url))
            if body:
                return body
    return None


def entries(state_dir) -> dict:
    if not state_dir:
        return {}
    try:
        with open(os.path.join(state_dir, CACHE_FILE), encoding="utf-8") as handle:
            raw = json.load(handle)
        return {k: v for k, v in raw.items() if isinstance(v, dict) and isinstance(v.get("at"), str)}
    except (OSError, ValueError, AttributeError):
        return {}


def images(raw: dict) -> dict[str, str]:
    return {k: v["png"] for k, v in raw.items() if isinstance(v.get("png"), str)}


def load(state_dir) -> dict[str, str]:
    return images(entries(state_dir))


def fresh(entry, now: datetime) -> bool:
    if not entry:
        return False
    try:
        at = datetime.fromisoformat(entry["at"])
        return now - at < (HIT_TTL if entry.get("png") else MISS_TTL)
    except (ValueError, TypeError):
        return False


def refresh(state_dir, urls, now: datetime, fetch=fetch_icon, clock=time.monotonic) -> dict[str, str]:
    if not state_dir:
        return {}
    import gheymat_news
    raw = entries(state_dir)
    hosts = {key_of(u): host_of(u) for u in urls if key_of(u)}
    due = [k for k in hosts if not fresh(raw.get(k), now)][:MAX_NEW_PER_RUN]
    deadline = clock() + RUN_SECONDS
    stamp = now.astimezone(timezone.utc).isoformat()
    for key in due:
        left = deadline - clock()
        if left < HOST_SECONDS:
            break
        try:
            body = gheymat_news.call_bounded(lambda: fetch(hosts[key]), min(left, HOST_SECONDS + 1))
        except Exception:
            body = None
        previous = (raw.get(key) or {}).get("png")
        raw[key] = {"png": base64.b64encode(body).decode("ascii") if body else previous, "at": stamp}
    raw = dict(sorted(raw.items(), key=lambda e: e[1]["at"], reverse=True)[:MAX_CACHED])
    if due:
        try:
            os.makedirs(state_dir, exist_ok=True)
            target = os.path.join(state_dir, CACHE_FILE)
            with open(target + ".tmp", "w", encoding="utf-8") as handle:
                json.dump(raw, handle)
            os.replace(target + ".tmp", target)
        except OSError:
            pass
    return images(raw)


def attach(rows: list[dict], cache: dict, room: int) -> tuple[list[dict], dict]:
    out, used = [], {}
    for row in rows:
        clean = {k: v for k, v in row.items() if k != "icon"}
        key = row.get("icon") or key_of(row.get("url"))
        image = cache.get(key)
        if image:
            cost = len(key) + 10 + (0 if key in used else len(key) + len(image) + 6)
            if cost <= room:
                clean["icon"] = key
                used[key] = image
                room -= cost
        out.append(clean)
    return out, used
