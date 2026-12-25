import json
import pathlib
import sys

from test_markets import NOW, Session, page, run

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import car_specs
import car_types
import gheymat_markets as mk

BODIES = {"suv", "sedan", "hatchback", "pickup", "van"}
FUELS = {"petrol", "hybrid", "electric", "dualFuel", "diesel"}
DENA = "دنا پلاس MT6"


def known_types():
    return json.loads(car_types.MAPPING.read_text(encoding="utf-8"))


def test_every_name_is_a_known_car():
    names = json.loads(mk.NAMES_FILE.read_text(encoding="utf-8"))
    assert set(known_types()) <= set(names)


def test_every_value_is_one_the_apps_know():
    for entry in known_types().values():
        assert entry and set(entry) <= {"body", "fuel"}
        assert entry.get("body", "suv") in BODIES
        assert entry.get("fuel", "petrol") in FUELS


def test_electric_agrees_with_the_specs():
    specs = json.loads(car_specs.MAPPING.read_text(encoding="utf-8"))["names"]
    for name, entry in known_types().items():
        gearbox = specs.get(name, {}).get("specs", {}).get("gearbox", {}).get("type")
        if "fuel" in entry and gearbox:
            assert (entry["fuel"] == "electric") == (gearbox == "ev"), name


def test_the_car_document_carries_body_and_fuel(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    rows = {r["name"]["fa"]: r for g in docs[mk.CARS]["groups"] for r in g["rows"]}
    assert {key: rows[DENA][key] for key in ("body", "fuel")} == {"body": "sedan", "fuel": "petrol"}
    assert all({key: row[key] for key in ("body", "fuel") if key in row} == known_types().get(name, {}) for name, row in rows.items())


def test_an_unknown_car_still_publishes_without_body_and_fuel(tmp_path):
    docs = {}
    run(tmp_path, docs, Session(page({}).replace(DENA, "خودرو 0")))
    row = next(r for g in docs[mk.CARS]["groups"] for r in g["rows"] if r["name"]["fa"] == "خودرو 0")
    assert not {"body", "fuel"} & set(row)


def test_a_changed_type_is_republished_without_a_new_price(tmp_path):
    docs = {}
    run(tmp_path, docs, Session())
    for group in docs[mk.CARS]["groups"]:
        for row in group["rows"]:
            row.pop("body", None)
    written = run(tmp_path, docs, Session(), NOW + 60)
    assert any("body" in r for g in written[mk.CARS]["groups"] for r in g["rows"])
    assert mk.CARS not in run(tmp_path, docs, Session(), NOW + 120)
