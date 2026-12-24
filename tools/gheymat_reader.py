from __future__ import annotations

import os
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import verify_sealed
from gheymat_seal import DEFAULT_KID, KEY_LEN, opaque_path, unb64


@dataclass
class Reader:
    payload_key: bytes
    public_key: dict[int, Ed25519PublicKey]

    @classmethod
    def from_env(cls) -> "Reader | None":
        raw = os.environ.get("GHEYMAT_PAYLOAD_KEY")
        if not raw:
            return None
        payload = unb64(raw)
        if len(payload) != KEY_LEN:
            raise SystemExit("GHEYMAT_PAYLOAD_KEY must be base64 of 32 raw bytes")
        pinned = Ed25519PublicKey.from_public_bytes(unb64(verify_sealed.PUBLIC_KEY_B64))
        return cls(payload, {DEFAULT_KID: pinned})

    def opaque_path(self, logical: str) -> str:
        return opaque_path(self.payload_key, logical)
