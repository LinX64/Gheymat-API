import hashlib
import json
import pathlib
import sys

from test_markets import NOW, Session, page, run

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import car_photos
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
    assert sorted(p["file"] for p in photos.values()) == sorted(f.name for f in car_photos.FOLDER.iterdir())
    for slug, photo in photos.items():
        data = (car_photos.FOLDER / photo["file"]).read_bytes()
        assert data[:2] == b"\xff\xd8" and len(data) <= 80_000
        assert photo["file"] == f"{slug}-{hashlib.sha256(data).hexdigest()[:10]}.jpg"


def test_every_photo_has_an_allowed_licence_and_full_credit():
    for photo in car_photos.mapping()["photos"].values():
        assert photo["author"] and "unknown" not in photo["author"].lower()
        expected = f"https://creativecommons.org/{LICENCE_PATHS[photo['licence']]}"
        assert photo["licenceUrl"].removesuffix("/deed.en") == expected
        assert photo["source"].startswith("https://commons.wikimedia.org/wiki/File:")


def test_the_car_document_lists_each_used_photo_once(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    rows = [r for g in docs[mk.CARS]["groups"] for r in g["rows"]]
    assert {r.get("photo") for r in rows} == {"dena-plus", None}
    assert list(docs[mk.CARS]["photos"]) == ["dena-plus"]
    photo = docs[mk.CARS]["photos"]["dena-plus"]
    assert sorted(photo) == ["author", "licence", "licenceUrl", "path", "source"]
    assert photo["path"].startswith("/photos/cars/dena-plus-")
    assert (car_photos.FOLDER / photo["path"].rsplit("/", 1)[1]).is_file()


def test_cars_without_a_photo_still_publish(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page({}).replace(DENA, "خودرو 0")))
    assert docs[mk.CARS]["photos"] == {}
    assert all("photo" not in r for g in docs[mk.CARS]["groups"] for r in g["rows"])
    assert docs[mk.CARS]["groups"][0]["rows"]


def test_a_changed_photo_is_republished_without_a_new_price(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    docs[mk.CARS]["photos"]["dena-plus"]["path"] = "/photos/cars/old.jpg"
    written = run(tmp_path, docs, Session(), NOW + 60)
    assert written[mk.CARS]["photos"]["dena-plus"]["path"] != "/photos/cars/old.jpg"
    assert mk.CARS not in run(tmp_path, docs, Session(), NOW + 120)


def test_a_car_that_lost_its_photo_loses_the_key():
    groups = [{"id": "domestic", "rows": [{"name": {"fa": "خودرو 0"}, "photo": "gone"}]}]
    assert car_photos.attached(groups) == ([{"id": "domestic", "rows": [{"name": {"fa": "خودرو 0"}}]}], {})


def test_photo_headers_cache_for_a_year_and_name_the_type():
    block = next(b for b in site_versions.headers_text().split("\n\n") if b.startswith("/photos/cars/*"))
    assert block.splitlines()[1:] == ["  Cache-Control: public, max-age=31536000, immutable",
                                      "  Content-Type: image/jpeg"]
