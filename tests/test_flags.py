import json
import pathlib
import re
import struct
import sys

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import flags
import site_versions


def drawings():
    return sorted((flags.FOLDER / "1").iterdir())


def emoji_codes():
    rows = json.loads((TOOLS / "instruments.json").read_text(encoding="utf-8"))
    pairs = [row.get("flag", "") for row in rows]
    return {"".join(chr(ord(c) - 0x1F1E6 + ord("a")) for c in pair)
            for pair in pairs if len(pair) == 2 and all("\U0001F1E6" <= c <= "\U0001F1FF" for c in pair)}


def test_every_flag_is_a_small_square_png_with_alpha_named_by_its_code():
    assert len(drawings()) >= 198
    for file in drawings():
        assert re.fullmatch(r"[a-z]{2}\.png", file.name)
        data = file.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR" and len(data) <= 30_000
        assert struct.unpack(">II", data[16:24]) == (160, 160)
        assert data[25] == 6


def test_every_flag_emoji_of_the_rates_has_a_drawing():
    codes = emoji_codes()
    assert codes
    assert codes <= {file.stem for file in drawings()}


def test_the_drawings_come_with_their_licence():
    assert "Copyright (c) 2026 HatScripts" in (flags.FOLDER / "LICENSE").read_text(encoding="utf-8")


def test_flag_headers_cache_for_a_year_and_name_the_type():
    block = next(b for b in site_versions.headers_text().split("\n\n") if b.startswith("/icons/flags/*"))
    assert block.splitlines()[1:] == ["  Cache-Control: public, max-age=31536000, immutable",
                                      "  Content-Type: image/png"]
