import hashlib
import json
import pathlib
import sys

import pytest
from test_markets import NOW, Session, page, run

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import car_photos
import car_types
import gheymat_markets as mk
import site_versions

LICENCE_PATHS = {
    "CC0": "publicdomain/zero/1.0",
    "Public domain": "publicdomain/mark/1.0",
    "CC BY 2.0": "licenses/by/2.0",
    "CC BY 3.0": "licenses/by/3.0",
    "CC BY 4.0": "licenses/by/4.0",
    "CC BY-SA 2.0": "licenses/by-sa/2.0",
    "CC BY-SA 3.0": "licenses/by-sa/3.0",
    "CC BY-SA 3.0 de": "licenses/by-sa/3.0/de",
    "CC BY-SA 4.0": "licenses/by-sa/4.0",
}
DENA = "دنا پلاس MT6"


def test_every_mapped_name_is_a_known_car_and_resolves_to_a_photo():
    known = car_photos.mapping()
    names = json.loads(mk.NAMES_FILE.read_text(encoding="utf-8"))
    assert set(known["names"]) <= set(names)
    assert set(known["names"].values()) == set(known["photos"])


def test_every_file_exists_is_small_and_is_named_after_its_content():
    photos = car_photos.mapping()["photos"]
    pictures = {**photos, **car_photos.mapping()["drawings"]}
    assert sorted(p["file"] for p in pictures.values()) == sorted(f.name for f in car_photos.FOLDER.iterdir())
    for slug, photo in pictures.items():
        data = (car_photos.FOLDER / photo["file"]).read_bytes()
        assert data[:2] == b"\xff\xd8" and len(data) <= 80_000
        assert photo["file"] == f"{slug}-{hashlib.sha256(data).hexdigest()[:10]}.jpg"


def test_every_photo_has_an_allowed_licence_and_full_credit():
    for photo in car_photos.mapping()["photos"].values():
        assert photo["author"] and "unknown" not in photo["author"].lower()
        expected = f"https://creativecommons.org/{LICENCE_PATHS[photo['licence']]}"
        assert photo["licenceUrl"].removesuffix("/deed.en") == expected
        assert photo["source"].startswith("https://commons.wikimedia.org/wiki/File:")
        assert "drawing" not in photo


def test_every_body_type_has_a_drawing_credited_to_gheymat():
    drawings = car_photos.mapping()["drawings"]
    bodies = {car["body"] for car in json.loads(car_types.MAPPING.read_text(encoding="utf-8")).values() if "body" in car}
    assert set(drawings) == {f"drawing-{body}" for body in bodies}
    for drawing in drawings.values():
        assert {key: value for key, value in drawing.items() if key != "file"} == {
            "author": "Gheymat", "licence": "Gheymat drawing", "licenceUrl": "https://gheymatapp.com",
            "source": "https://gheymatapp.com", "drawing": True}


def test_every_known_car_gets_a_picture():
    names = json.loads(mk.NAMES_FILE.read_text(encoding="utf-8"))
    groups = [{"id": "domestic", "rows": [{"name": {"fa": name}} for name in names]}]
    out, used = car_photos.attached(car_types.attached(groups))
    assert all(row["photo"] in used for row in out[0]["rows"])


def test_the_car_document_lists_each_used_photo_once(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    rows = [r for g in docs[mk.CARS]["groups"] for r in g["rows"]]
    assert all(r["photo"] in docs[mk.CARS]["photos"] for r in rows)
    photo = docs[mk.CARS]["photos"]["dena-plus"]
    assert sorted(photo) == ["author", "licence", "licenceUrl", "path", "source"]
    assert photo["path"].startswith("/photos/cars/dena-plus-")
    assert (car_photos.FOLDER / photo["path"].rsplit("/", 1)[1]).is_file()


def test_a_car_without_a_photo_publishes_the_drawing_of_its_body(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page({}).replace(DENA, "سایپا 151 GX")))
    row = docs[mk.CARS]["groups"][0]["rows"][0]
    assert (row["body"], row["photo"]) == ("pickup", "drawing-pickup")
    drawing = docs[mk.CARS]["photos"]["drawing-pickup"]
    assert sorted(drawing) == ["author", "drawing", "licence", "licenceUrl", "path", "source"]
    assert (car_photos.FOLDER / drawing["path"].rsplit("/", 1)[1]).is_file()


def test_a_changed_photo_is_republished_without_a_new_price(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    docs[mk.CARS]["photos"]["dena-plus"]["path"] = "/photos/cars/old.jpg"
    written = run(tmp_path, docs, Session(), NOW + 60)
    assert written[mk.CARS]["photos"]["dena-plus"]["path"] != "/photos/cars/old.jpg"
    assert mk.CARS not in run(tmp_path, docs, Session(), NOW + 120)


@pytest.mark.parametrize("body", [None, "spaceship"])
def test_a_car_of_unknown_body_that_lost_its_photo_gets_the_suv_drawing(body):
    row = {"name": {"fa": "خودرو 0"}, "body": body}
    groups, used = car_photos.attached([{"id": "domestic", "rows": [{**row, "photo": "gone"}]}])
    assert groups == [{"id": "domestic", "rows": [{**row, "photo": "drawing-suv"}]}]
    assert list(used) == ["drawing-suv"]


def test_photo_headers_cache_for_a_year_and_name_the_type():
    block = next(b for b in site_versions.headers_text().split("\n\n") if b.startswith("/photos/cars/*"))
    assert block.splitlines()[1:] == ["  Cache-Control: public, max-age=31536000, immutable",
                                      "  Content-Type: image/jpeg"]
