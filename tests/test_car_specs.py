import json
import pathlib
import sys

from test_markets import NOW, Session, page, run

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import car_specs
import gheymat_markets as mk

RANGES = {"engineL": (0.6, 6.5), "powerHp": (40, 700), "torqueNm": (50, 1000), "fuelL100": (2, 20), "cylinders": (2, 16)}
INTEGERS = ("cylinders", "powerHp", "torqueNm")
GEARBOXES = ("manual", "automatic", "cvt", "dct", "ev")
DENA = "دنا پلاس MT6"


def known_specs():
    return json.loads(car_specs.MAPPING.read_text(encoding="utf-8"))


def test_every_name_is_a_known_car():
    names = json.loads(mk.NAMES_FILE.read_text(encoding="utf-8"))
    assert set(known_specs()["names"]) <= set(names)


def test_every_value_is_in_range_and_of_the_right_type():
    for entry in known_specs()["names"].values():
        specs = entry["specs"]
        assert specs and set(specs) <= {*RANGES, "turbo", "gearbox"}
        for key, (low, high) in RANGES.items():
            if key in specs:
                assert type(specs[key]) in ((int,) if key in INTEGERS else (int, float))
                assert low <= specs[key] <= high
        assert type(specs.get("turbo", False)) is bool
        if "gearbox" in specs:
            gearbox = specs["gearbox"]
            assert set(gearbox) <= {"type", "speeds"} and gearbox["type"] in GEARBOXES
            speeds = gearbox.get("speeds", 1)
            assert type(speeds) is int and 1 <= speeds <= 10
            assert gearbox["type"] != "ev" or not {"engineL", "cylinders", "turbo", "fuelL100"} & set(specs)


def test_every_row_has_an_open_source_that_is_credited():
    known = known_specs()
    prefixes = tuple(c["url"] for c in known["credit"])
    assert all(c["en"] and c["fa"] for c in known["credit"])
    for entry in known["names"].values():
        assert entry["source"].startswith(prefixes) and entry["source"] not in prefixes


def test_the_car_document_carries_specs_and_their_credit(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    rows = [r for g in docs[mk.CARS]["groups"] for r in g["rows"]]
    specs = {r["name"]["fa"]: r["specs"] for r in rows if "specs" in r}
    assert specs == {DENA: known_specs()["names"][DENA]["specs"]}
    assert [c["url"] for c in docs[mk.CARS]["specsCredit"]] == ["https://fa.wikipedia.org/"]


def test_cars_without_specs_publish_without_the_keys(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page({}).replace(DENA, "خودرو 0")))
    assert "specsCredit" not in docs[mk.CARS]
    assert all("specs" not in r for g in docs[mk.CARS]["groups"] for r in g["rows"])


def test_changed_specs_are_republished_without_a_new_price(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    docs[mk.CARS]["groups"][0]["rows"][0]["specs"] = {"engineL": 9}
    written = run(tmp_path, docs, Session(), NOW + 60)
    assert written[mk.CARS]["groups"][0]["rows"][0]["specs"] == known_specs()["names"][DENA]["specs"]
    assert mk.CARS not in run(tmp_path, docs, Session(), NOW + 120)


def test_a_car_that_lost_its_specs_loses_the_key():
    groups = [{"id": "domestic", "rows": [{"name": {"fa": "خودرو 0"}, "specs": {"engineL": 1.5}}]}]
    assert car_specs.attached(groups) == ([{"id": "domestic", "rows": [{"name": {"fa": "خودرو 0"}}]}], [])
