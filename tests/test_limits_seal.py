import base64
import json

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

import gheymat_seal as gs
import verify_sealed as vs
from test_verify_sealed import DIRECT, MASTER, SIGNING, publish, snapshot

SEALER = gs.Sealer(MASTER, SIGNING)
PUBLIC = SIGNING.public_key()
KEYS = {gs.DEFAULT_KID: PUBLIC}
NONCE = bytes(12)


def opened(envelope, logical="v1/x", **kw):
    return gs.open_envelope(envelope, MASTER, PUBLIC, logical, max_age=None, max_future=None, **kw)


def signed(plaintext=None, ciphertext=None, issued=0, kid=1, logical="v1/x"):
    aad = gs.header(logical, issued, NONCE, kid)
    if ciphertext is None:
        ciphertext = ChaCha20Poly1305(SEALER.enc_key).encrypt(NONCE, plaintext, aad)
    return {"v": 2, "kid": kid, "issued": issued, "nonce": gs.b64(NONCE), "ciphertext": gs.b64(ciphertext),
            "sig": gs.b64(SIGNING.sign(aad + ciphertext))}


def padded(path, size):
    body = path.read_bytes()
    path.write_bytes(body + b" " * (size - len(body)))


def test_an_empty_plaintext_has_a_valid_length_but_is_not_json():
    with pytest.raises(gs.EnvelopeError, match="plaintext is not JSON"):
        opened(signed(b""))
    with pytest.raises(gs.EnvelopeError, match="bad field length"):
        opened(signed(ciphertext=bytes(15)))


def test_base64_with_foreign_characters_is_rejected():
    with pytest.raises(gs.EnvelopeError):
        gs.unb64("QUJD!!!!")


@pytest.mark.parametrize("length,issued,kid,version", [(1, 0, 0, 0), (65535, (1 << 63) - 1, 255, 255)])
def test_header_accepts_the_extremes_of_every_field(length, issued, kid, version):
    out = gs.header("a" * length, issued, NONCE, kid, version)
    assert out.endswith(issued.to_bytes(8, "big") + NONCE)


@pytest.mark.parametrize("logical,issued,kid,version", [
    ("", 0, 1, 2), ("a" * 65536, 0, 1, 2), ("a", -1, 1, 2), ("a", 1 << 63, 1, 2),
    ("a", 0, -1, 2), ("a", 0, 256, 2), ("a", 0, 1, -1), ("a", 0, 1, 256),
])
def test_header_rejects_one_past_each_limit(logical, issued, kid, version):
    with pytest.raises(ValueError, match="header field out of range"):
        gs.header(logical, issued, NONCE, kid, version)


@pytest.mark.parametrize("kid", [0, 255])
def test_key_ids_at_both_ends_open(kid):
    assert opened(signed(b"1", kid=kid)) == 1


@pytest.mark.parametrize("kid", [-1, 256])
def test_key_ids_past_the_ends_are_bad(kid):
    with pytest.raises(gs.EnvelopeError, match="bad key id"):
        opened(dict(signed(b"1"), kid=kid))


@pytest.mark.parametrize("issued", [0, (1 << 63) - 1])
def test_issue_times_at_both_ends_open(issued):
    assert opened(signed(b"1", issued=issued)) == 1


@pytest.mark.parametrize("issued", [-1, 1 << 63])
def test_issue_times_past_the_ends_are_rejected(issued):
    with pytest.raises(gs.EnvelopeError, match="issued out of range"):
        opened(dict(signed(b"1"), issued=issued))


def test_key_material_derived_for_paths_and_encryption_is_not_printed():
    assert "path_key" not in repr(SEALER)
    assert "enc_key" not in repr(SEALER)


def test_reroll_gives_up_after_sixteen_tries(monkeypatch):
    tries = []
    real = gs.os.urandom
    monkeypatch.setattr(gs.os, "urandom", lambda n: tries.append(n) or real(n))
    monkeypatch.setattr(gs, "CREDENTIAL_LOOKALIKE", gs.re.compile("sig"))
    envelope = SEALER.seal("v1/x", 1, issued=0)
    assert len(tries) == 16
    assert opened(envelope) == 1


def state_file(tmp_path, size):
    path = tmp_path / SEALER.opaque_path("v1/x")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(SEALER.seal("v1/x", [1], issued=0)), encoding="utf-8")
    padded(path, size)
    return path


def test_published_state_is_read_up_to_64_mib(tmp_path):
    state_file(tmp_path, 67108864)
    assert gs.load_published(tmp_path, "v1/x", SEALER) == [1]
    state_file(tmp_path, 67108865)
    assert gs.load_published(tmp_path, "v1/x", SEALER) is None


def test_gate_reads_an_envelope_up_to_2_mib(tmp_path):
    path = publish(tmp_path, snapshot())
    padded(path, 2097152)
    assert vs.verify(tmp_path, MASTER, KEYS, None, 900) == len(DIRECT)
    padded(path, 2097153)
    with pytest.raises(ValueError, match="envelope too large"):
        vs.verify(tmp_path, MASTER, KEYS, None, 900)


def test_gate_needs_at_least_29_direct_codes(tmp_path):
    publish(tmp_path, snapshot(DIRECT[:29]))
    assert vs.verify(tmp_path, MASTER, KEYS, None, 900) == 29
    publish(tmp_path, snapshot(DIRECT[:28]))
    with pytest.raises(ValueError, match="unexpected rate codes"):
        vs.verify(tmp_path, MASTER, KEYS, None, 900)


def bare_site(tmp_path, documents, size=None):
    site = tmp_path / "site"
    (site / "d").mkdir(parents=True)
    (site / "versions.json").write_text('{"schema": 1}', encoding="utf-8")
    (site / "_headers").write_text("", encoding="utf-8")
    for logical in documents:
        name = SEALER.opaque_path(f"v1/{logical}")
        root, copy = site / name, site / "v1" / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        root.write_text(json.dumps(SEALER.seal(f"v1/{logical}", {}, issued=0)), encoding="utf-8")
        if size:
            padded(root, size)
        copy.write_bytes(root.read_bytes())
    return site


def test_a_site_with_no_documents_at_all_is_consistent(tmp_path):
    assert vs.verify_site(bare_site(tmp_path, []), MASTER, KEYS) == {"v1": 0, "v2": 0}


def test_a_derived_version_may_not_lose_the_only_source_document(tmp_path):
    with pytest.raises(ValueError, match="version has no documents"):
        vs.verify_site(bare_site(tmp_path, ["latest"]), MASTER, KEYS)


def test_site_documents_are_accepted_up_to_64_mib(tmp_path, monkeypatch):
    monkeypatch.setattr(vs.site_versions, "VERSIONS", vs.site_versions.VERSIONS[:1])
    site = bare_site(tmp_path, ["latest"], 67108864)
    assert vs.verify_site(site, MASTER, KEYS) == {"v1": 1}


def test_site_gate_exits_zero_when_it_passes(tmp_path, monkeypatch):
    site = bare_site(tmp_path, [])
    monkeypatch.setenv("GHEYMAT_PAYLOAD_KEY", base64.b64encode(MASTER).decode())
    monkeypatch.setattr(vs.sys, "argv", ["verify_sealed.py", "--site", str(site)])
    code = vs.main()
    assert code == 0 and type(code) is int
