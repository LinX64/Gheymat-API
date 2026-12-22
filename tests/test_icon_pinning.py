import pathlib
import sys

import requests

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import news_icons as icons


class Resp:
    status_code = 404
    headers = {}

    def close(self):
        pass


class Session:
    def __init__(self):
        self.adapter, self.sent = None, []

    def mount(self, prefix, adapter):
        self.adapter = adapter

    def get(self, url, headers=None, timeout=None, stream=None, allow_redirects=None):
        self.sent.append((url, self.adapter.address, headers["Host"]))
        return Resp()


def fake_resolver():
    calls = []

    def resolve(host):
        calls.append(host)
        return ["93.184.216.34"] if len(calls) == 1 else ["10.0.0.1"]

    return resolve, calls


def test_each_request_resolves_once_and_uses_that_address():
    resolve, calls = fake_resolver()
    session = Session()
    icons.download("https://a.example/favicon.ico", session, resolve, lambda: 0.0, 1.0, 100)
    assert session.sent == [("https://a.example/favicon.ico", "93.184.216.34", "a.example")]
    assert calls == ["a.example"]


def test_ipv4_is_preferred():
    session = Session()
    icons.download("https://a.example/i", session, lambda host: ["2606:2800:220:1::1", "93.184.216.34"],
                   lambda: 0.0, 1.0, 100)
    assert session.sent[0][1] == "93.184.216.34"


def test_one_private_address_blocks_the_host():
    session = Session()
    icons.download("https://a.example/i", session, lambda host: ["93.184.216.34", "10.0.0.1"], lambda: 0.0, 1.0, 100)
    assert session.sent == []


def test_adapter_connects_to_the_address_and_verifies_the_name():
    adapter = icons.PinnedAdapter("93.184.216.34")
    request = requests.Request("GET", "https://a.example/favicon.ico").prepare()
    host, pool = adapter.build_connection_pool_key_attributes(request, True)
    assert host["host"] == "93.184.216.34" and host["scheme"] == "https"
    assert pool["server_hostname"] == pool["assert_hostname"] == "a.example"
    assert pool["cert_reqs"] == "CERT_REQUIRED"


def test_own_session_ignores_proxy_settings(monkeypatch):
    made = []
    monkeypatch.setattr(icons, "download", lambda url, http, *a: made.append(http))
    icons.fetch_icon("a.example", resolve=lambda host: [], clock=lambda: 0.0)
    assert made and made[0].trust_env is False
