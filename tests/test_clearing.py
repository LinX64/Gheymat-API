import copy
import json
import pathlib
import sys
from datetime import UTC, datetime

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import gheymat_clearing as gc
import verify_sealed

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SOURCE = json.loads(gc.SOURCE.read_text(encoding="utf-8"))
KEYS = {"version", "generatedAt", "tz", "normal", "short", "shortWeekdays", "closedWeekdays", "holidays"}


def test_shape_and_values():
    doc = gc.build(SOURCE)
    assert set(doc) == KEYS
    assert doc["version"] == 1 and doc["tz"] == "Asia/Tehran"
    assert doc["generatedAt"] == "2026-12-25T00:00:00Z"
    assert doc["normal"] == {"paya": ["03:45", "09:45", "12:45", "18:45"], "satnaCutoff": "13:00"}
    assert doc["short"] == {"paya": ["12:45"], "satnaCutoff": "12:00"}
    assert doc["shortWeekdays"] == ["thu"] and doc["closedWeekdays"] == ["fri"]
    assert doc["holidays"][0] == "2027-01-06" and doc["holidays"][-1] == "2027-06-15"


def test_holidays_sorted_valid_and_kept():
    src = copy.deepcopy(SOURCE)
    src["holidays"] = ["2026-12-21", "2027-03-21"]
    assert gc.build(src)["holidays"] == ["2026-12-21", "2027-03-21"]
    for bad in (["2027-03-21", "2026-12-21"], ["2026-13-01"], ["2026-12-21", "2026-12-21"], [5]):
        src["holidays"] = bad
        try:
            gc.build(src)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_bad_times_rejected():
    for mutate in (lambda s: s["normal"].update(paya=["10:45", "03:45"]),
                   lambda s: s["normal"].update(paya=["25:00"]),
                   lambda s: s["short"].update(satnaCutoff="1430"),
                   lambda s: s.update(shortWeekdays=["xyz"]),
                   lambda s: s.update(tz="UTC")):
        src = copy.deepcopy(SOURCE)
        mutate(src)
        try:
            gc.build(src)
        except ValueError:
            continue
        raise AssertionError("accepted")


def test_publish_writes_logical_path_and_never_raises(tmp_path):
    written = {}
    doc = gc.publish(lambda logical, obj: written.update({logical: obj}), NOW, lambda *_: None)
    assert written == {"v1/ai/clearing": doc}
    broken = tmp_path / "s.json"
    broken.write_text("{", encoding="utf-8")
    logs = []
    assert gc.publish(lambda *_: 1 / 0, NOW, logs.append, broken) is None
    assert gc.publish(lambda *_: 1 / 0, NOW, logs.append) is None
    assert len(logs) == 2


def test_holiday_horizon_warning_only():
    logs = []
    gc.publish(lambda *_: None, NOW, logs.append)
    assert not logs
    gc.publish(lambda *_: None, datetime(2027, 4, 20, tzinfo=UTC), logs.append)
    assert any("holidays" in m for m in logs)
    far = gc.build({**SOURCE, "holidays": ["2027-06-01"]})
    assert gc.holidays_cover(far, NOW)


def test_sealed_inclusion():
    assert "ai/clearing" in verify_sealed.AI_DOCS
    assert "ai/clearing" in verify_sealed.relative_logicals(["ai"], {"usd"})
