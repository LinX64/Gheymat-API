#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "tools"), str(Path(__file__).resolve().parent)]
import gheymat_seal as gs
import suggestion_docs as sd
from make_sealed_vectors import TEST_PAYLOAD_KEY as KEY
from make_sealed_vectors import TEST_SIGNING_SEEDS
from suggestion_samples import LATER, agree, news_view, two_day_records

OUT = Path(__file__).resolve().parent / "fixtures" / "sealed-invest.json"
SEED = TEST_SIGNING_SEEDS[1]
PASSED = {"state": "passed", "looks": [], "paused": False, "next_look": None}
DAY_ONE = {side: {**agree("btc", "eth", "sol")[side], **agree("xrp", direction="down")[side]} for side in ("chart", "news")}
DAY_TWO = {**DAY_ONE, "news": {**DAY_ONE["news"], "sol": news_view("down")}}


def made() -> dict:
    signing, records = Ed25519PrivateKey.from_private_bytes(SEED), two_day_records()
    sealer = gs.Sealer(KEY, signing, kid=1)
    passed = [*records[:-1], {**records[-1], "gate": PASSED}]
    unproven = two_day_records((DAY_ONE, DAY_TWO))
    approved = {"SUGGESTIONS_MODE": f"unproven:{sd.WORDING}:owner:{sd.iso_day(LATER)}",
                "SUGGESTIONS_WITHDRAWN": unproven[-1]["markets"]["eth"]["idea"]["id"]}
    vectors = [{"name": name, "logical": sd.IDEAS, "issued": LATER,
                "envelope": json.dumps(sealer.seal(sd.IDEAS, sd.ideas_doc(body, LATER, env), issued=LATER), separators=(",", ":"))}
               for name, body, env in (("recording", records, {}), ("passed", passed, {}), ("unproven", unproven, approved))]
    return {"note": "TEST keys and sample prices only.", "payloadKey": gs.b64(KEY),
            "signingPublicKeys": {"1": gs.b64(signing.public_key().public_bytes_raw())},
            "opaquePath": sealer.opaque_path(sd.IDEAS), "vectors": vectors}


if __name__ == "__main__":
    OUT.write_text(json.dumps(made(), indent=2) + "\n", encoding="utf-8")
