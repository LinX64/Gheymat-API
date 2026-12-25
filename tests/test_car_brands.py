import json
import pathlib
import sys

from test_markets import NOW, Session, page, run

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import car_brands
import gheymat_markets as mk

ORIGINS = {"IR", "CN", "JP", "KR", "DE", "FR", "SE"}
DENA = "دنا پلاس MT6"


def known():
    return json.loads(car_brands.MAPPING.read_text(encoding="utf-8"))


def test_every_name_is_a_known_car():
    names = json.loads(mk.NAMES_FILE.read_text(encoding="utf-8"))
    assert set(known()["cars"]) <= set(names)


def test_every_brand_is_named_in_both_languages_and_has_an_origin():
    for key, brand in known()["brands"].items():
        assert set(brand) == ({"name"} if key == "mg" else {"name", "origin"})
        assert brand["name"]["en"] and brand["name"]["fa"]
        assert brand.get("origin", "IR") in ORIGINS


def test_every_car_points_to_a_brand_and_a_named_model():
    brands = known()["brands"]
    for entry in known()["cars"].values():
        assert set(entry) == {"brand", "model"}
        assert entry["brand"] in brands
        assert entry["model"]["en"] and entry["model"]["fa"]


def test_one_model_has_one_persian_name():
    names = {}
    for entry in known()["cars"].values():
        key = (entry["brand"], entry["model"]["en"])
        assert names.setdefault(key, entry["model"]["fa"]) == entry["model"]["fa"], key


def test_popular_brands_exist_and_do_not_repeat():
    for side in ("all", "domestic", "imported"):
        keys = known()["popular"][side]
        assert len(keys) == len(set(keys)) == 8
        assert set(keys) <= set(known()["brands"])


def test_the_car_document_carries_brands(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    document = docs[mk.CARS]
    rows = [r for g in document["groups"] for r in g["rows"]]
    dena = next(r for r in rows if r["name"]["fa"] == DENA)
    assert dena["brand"] == "iran-khodro"
    assert dena["model"]["en"] == "Dena"
    assert {r["brand"] for r in rows if "brand" in r} == set(document["brands"])
    assert all(set(keys) <= set(document["brands"]) for keys in document["popularBrands"].values())


def test_an_unknown_car_still_publishes_without_a_brand(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page({}).replace(DENA, "خودرو 0")))
    row = next(r for g in docs[mk.CARS]["groups"] for r in g["rows"] if r["name"]["fa"] == "خودرو 0")
    assert not {"brand", "model"} & set(row)


def test_new_brands_are_republished_without_a_new_price(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    docs[mk.CARS].pop("brands")
    assert "brands" in run(tmp_path, docs, Session(), NOW + 60)[mk.CARS]
    assert mk.CARS not in run(tmp_path, docs, Session(), NOW + 120)
