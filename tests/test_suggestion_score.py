import json
import math
import random
from statistics import fmean

import pytest

import suggestion_score as ss

H = ss.HOUR
START = 1_800_000_000 // ss.DAY * ss.DAY
SIDE = ss.COSTS["side"]


def hours(*rows, start=START):
    return {start + i * H: (*row, 1.0) for i, row in enumerate(rows) if row is not None}


def flat(count, price=100.0):
    return [(price, price, price, price)] * count


def idea(**changes):
    return {"id": "a", "market": "x", "side": "buy", "price": 102.0, "entry_low": 99.0, "entry_high": 101.0,
            "stop": 95.0, "targets": [111.0, 120.0], "made": START - 100, "until": START + 24 * H, **changes}


def mirror(rows):
    return [None if row is None else (200 - row[0], 200 - row[2], 200 - row[1], 200 - row[3]) for row in rows]


SELL = {"side": "sell", "price": 98.0, "entry_low": 99.0, "entry_high": 101.0, "stop": 105.0, "targets": [89.0, 80.0]}
AWAY, IN, HOLD = (105, 106, 104, 105), (103, 104, 100, 102), (102, 104, 100, 103)

CASES = [
    ([AWAY, IN, HOLD, (103, 112, 103, 110)], ("closed", "target", 111.0, 1, 4)),
    ([AWAY, IN, HOLD, (103, 103, 95, 96)], ("closed", "stop", 95.0, 1, 4)),
    ([AWAY, IN, HOLD, (93, 112, 92, 96)], ("closed", "stop", 93.0, 1, 4)),
    ([AWAY, IN, (103, 111, 95, 100)], ("closed", "stop", 95.0, 1, 3)),
    ([(103, 104, 95, 96)], ("closed", "stop", 95.0, 0, 1)),
    ([(103, 111, 101, 110), HOLD, (103, 111, 103, 110)], ("closed", "target", 111.0, 0, 3)),
    ([(103, 111, 101, 110)], ("running", None, None, 0, None)),
    ([AWAY, (105, 111, 104, 110), IN], ("never_entered", None, None, None, 2)),
    ([AWAY, (98, 98, 95, 96), IN], ("closed", "stop", 95.0, 1, 2)),
    ([AWAY] * 24, ("never_entered", None, None, None, 24)),
    ([AWAY] * 23, ("waiting", None, None, None, None)),
    ([AWAY, IN, *[HOLD] * 22], ("closed", "expired", 103, 1, 24)),
    ([AWAY, IN, *[HOLD] * 21], ("running", None, None, 1, None)),
    ([AWAY, IN, *[HOLD] * 22, (103, 103, 90, 91)], ("closed", "expired", 103, 1, 24)),
    ([AWAY, IN, None, *[HOLD] * 71], ("running", None, None, 1, None)),
    ([AWAY, IN, None, *[HOLD] * 72], ("closed", "unknown", 95.0, 1, 3)),
    ([AWAY, None, *[HOLD] * 72], ("closed", "unknown", 95.0, 1, 2)),
    ([AWAY, None, *[HOLD] * 71], ("waiting", None, None, None, None)),
]


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("rows, expected", CASES)
def test_what_happens_to_a_suggestion(rows, expected, side):
    state, reason, leave, entered, at = expected
    made = idea() if side == "buy" else idea(**SELL)
    found = ss.score(made, hours(*(rows if side == "buy" else mirror(rows))))
    assert found["state"] == state and found.get("reason") == reason
    assert found.get("closed_at") == (None if at is None else START + at * H)
    if entered is not None:
        assert found["entered"] == START + entered * H
    if leave is not None:
        assert found["exit"] == (leave if side == "buy" else 200 - leave)


def test_a_stop_reached_from_the_other_side_of_the_zone_is_no_entry():
    below = idea(price=97.0)
    assert ss.score(below, hours((97, 98, 95, 96), IN)) == {"state": "never_entered", "closed_at": START + H}


@pytest.mark.parametrize("price", [99.0, 100.0, 101.0])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_a_price_that_starts_in_the_zone_and_falls_to_the_stop_is_a_loss(price, side):
    rows = [(98, 98.5, 97, 98), (97, 98, 94, 95)]
    made = idea(price=price) if side == "buy" else idea(**{**SELL, "price": 200 - price})
    found = ss.score(made, hours(*(rows if side == "buy" else mirror(rows))))
    assert (found["state"], found["reason"], found["closed_at"]) == ("closed", "stop", START + 2 * H) and found["r"] < -1


def test_costs_come_off_a_win_and_add_to_a_loss():
    won = ss.score(idea(), hours(IN, (103, 112, 103, 110)))
    assert won["r"] == pytest.approx((10 - SIDE * (101 + 111)) / 6) and won["won"]
    assert won["change_percent"] == pytest.approx(100 * (10 - SIDE * 212) / 101)
    lost = ss.score(idea(), hours(IN, (103, 103, 95, 96)))
    assert lost["r"] == pytest.approx((-6 - SIDE * 196) / 6) and lost["won"] is False


def test_a_sell_also_pays_for_the_days_it_is_held():
    rows = mirror([IN, *[HOLD] * 11, (103, 112, 103, 110)])
    found = ss.score(idea(**SELL), hours(*rows))
    held = ss.COSTS["sell_per_day"] * 99 * 13 / 24
    assert found["r"] == pytest.approx((10 - SIDE * (99 + 89) - held) / 6)


def test_a_market_can_have_its_own_costs(monkeypatch):
    candles = hours(IN, (103, 112, 103, 110))
    monkeypatch.setitem(ss.RULES, "costs_by_market", {"x": {"side": 0.01, "sell_per_day": 0.0}})
    assert ss.score(idea(), candles)["r"] == pytest.approx((10 - 0.01 * 212) / 6)
    assert ss.score(idea(market="y"), candles)["r"] == pytest.approx((10 - SIDE * 212) / 6)


def test_a_result_of_exactly_zero_is_not_won(monkeypatch):
    monkeypatch.setattr(ss, "COSTS", {"side": 0.0, "sell_per_day": 0.0})
    assert ss.closed(idea(), START, 101.0, START + H, "expired")["won"] is False


def test_the_hour_in_which_it_was_made_does_not_count():
    candles = hours((103, 112, 90, 100), AWAY)
    assert ss.score(idea(made=START + 1), candles)["state"] == "waiting"
    assert ss.score(idea(made=START), candles)["reason"] == "stop"


def test_an_earlier_view_does_not_see_later_hours():
    candles = hours(AWAY, IN, (103, 112, 103, 110))
    assert ss.score(idea(), candles, START + H)["state"] == "waiting"
    assert ss.score(idea(), candles, START + 2 * H)["state"] == "running"
    assert ss.score(idea(), {})["state"] == "waiting"


def result(r, at, state="closed"):
    return {"state": state, "r": r, "closed_at": at, "won": r > 0} if state == "closed" else {"state": state}


def ideas(count, **changes):
    return [idea(id=f"{n:04}", **changes) for n in range(count)]


def test_the_summary_counts_everything_once_and_in_order_of_closing():
    made = ideas(7)
    results = [result(2.0, 50), result(-1.0, 20), result(-1.5, 30), result(1.0, 10), result(0, 0, "waiting"),
               result(0, 0, "never_entered"), result(0, 0, "running")]
    found = ss.summary(made, results)
    assert {k: found[k] for k in ("made", "closed", "waiting", "running", "never_entered")} == {
        "made": 7, "closed": 4, "waiting": 1, "running": 1, "never_entered": 1}
    assert found["total"] == 0.5 and found["mean"] == 0.125 and found["hit_rate"] == 0.5
    assert found["worst_fall"] == 2.5 and found["worst_fall_percent"] == 2.5 and found["return_percent"] == 0.5
    assert found["recent_poor"] is False


def test_an_empty_summary_has_no_rates():
    found = ss.summary([], [])
    assert found["mean"] is None and found["hit_rate"] is None and found["worst_fall"] == 0


def test_equal_closing_times_are_ordered_by_id():
    made = ideas(2)
    assert ss.summary(made, [result(-1.0, 5), result(1.0, 5)])["worst_fall"] == 1.0
    assert ss.summary(made, [result(1.0, 5), result(-1.0, 5)])["worst_fall"] == 1.0
    assert ss.summary(made[::-1], [result(1.0, 5), result(-3.0, 5)])["worst_fall"] == 3.0


@pytest.mark.parametrize("count, value, poor", [(29, -1.0, False), (30, -1.0, True), (30, 0.0, False), (30, 1.0, False)])
def test_poor_last_results_are_said_so(count, value, poor):
    results = [result(5.0, 0), *(result(value, 1 + n) for n in range(count - 1))]
    results[0]["r"] = value
    assert ss.summary(ideas(count), results)["recent_poor"] is poor


def test_holding_pays_two_sides_and_reports_its_worst_fall():
    candles = hours(*[(p, p, p, p) for p in (50, 100, 120, 90, 110)])
    found = ss.holding("x", candles, START + 2 * H + 5)
    assert found["return_percent"] == pytest.approx(100 * (0.1 - 2 * SIDE))
    assert found["worst_fall_percent"] == pytest.approx(25)
    assert ss.holding("x", hours(*flat(1)), START) is None


def test_random_entries_keep_side_distance_and_duration():
    same = ss.moved(idea(price=100.0), START + 5, 200.0)
    assert same == {"market": "x", "side": "buy", "price": 200.0, "entry_low": 198.0, "entry_high": 202.0, "stop": 190.0,
                    "targets": [pytest.approx(222.0)], "made": START + 5, "until": START + 24 * H}
    assert ss.moved(idea(**{**SELL, "price": 100.0}), START, 200.0)["side"] == "sell"


def walk(days, seed=3, start=START, price=100.0):
    rng, rows = random.Random(seed), []
    for _ in range(days * 24):
        close = price * math.exp(rng.gauss(0, 0.006))
        top, low = max(price, close) * (1 + rng.random() * 0.003), min(price, close) * (1 - rng.random() * 0.003)
        rows.append((price, top, low, close))
        price = close
    return hours(*rows, start=start)


def test_random_results_use_only_finished_slots_with_a_known_price():
    candles = walk(6)
    made = idea(made=START + 24 * H, until=START + 48 * H, price=100.0)
    end = ss.end_of(candles)
    good = [START + 24 * H, START + 50 * H]
    value = ss.random_result(made, candles, good, end)
    assert value[0] != 0 and 0 <= value[1] <= 1 and ss.random_result(made, candles, [START, *good, end - 23 * H], end) == value
    assert ss.random_result(made, candles, [end - 24 * H], end)[0] != 0
    assert ss.random_result(made, candles, [], end) == (0.0, 0.0)


def test_random_entries_that_never_close_count_as_nothing():
    made = idea(made=START + H, until=START + 25 * H, price=102.0)
    assert ss.random_result(made, hours(*flat(50, 102.0)), [START + H], START + 50 * H) == (0.0, 0.0)


def rows_of(values, start=START):
    return [(idea(id=str(n), made=start + n * ss.DAY + 5), v) for n, v in enumerate(values)]


def test_days_are_units():
    rows = [(idea(made=START), 1.0), (idea(made=START + ss.DAY - 1), 2.0), (idea(made=START + ss.DAY), 4.0),
            (idea(made=START - 1), 8.0), (idea(made=START + 2 * ss.DAY), 16.0)]
    assert ss.by_day(rows, START, 2) == ([3.0, 4.0], [2, 1])


def test_resampling_follows_the_written_recipe():
    rng = random.Random(1)
    sums, counts = [rng.gauss(0, 1) for _ in range(17)], [rng.choice((0, 1, 3)) for _ in range(17)]
    again, expected = random.Random(ss.GATE["seed"]), []
    for _ in range(ss.GATE["draws"]):
        days = [a + k for a in again.choices(range(11), k=3) for k in range(7)][:17]
        if number := sum(counts[d] for d in days):
            expected.append(sum(sums[d] for d in days) / number)
    assert ss.resampled(sums, counts) == pytest.approx(sorted(expected))


def test_too_few_days_give_no_interval():
    assert ss.resampled([1.0] * 6, [1] * 6) == [] and ss.limits([], 0.1) is None
    assert ss.resampled([1.0] * 7, [1] * 7)[0] == 1.0
    assert ss.resampled([0.0] * 7, [0] * 7) == []


def test_the_strict_interval_is_wider_than_the_plain_one():
    found = ss.intervals(rows_of([random.Random(n).gauss(0, 1) for n in range(60)]), START, 60)
    assert found["strict"][0] < found["plain"][0] < found["plain"][1] < found["strict"][1]
    values = ss.resampled(*ss.by_day(rows_of([random.Random(n).gauss(0, 1) for n in range(60)]), START, 60))
    assert found["plain"][0] == ss.quantile(values, 0.025) and found["strict"][1] == ss.quantile(values, 1 - 0.05 / 6)


def closed_rows(count, value, days=365):
    made = [idea(id=f"{n:04}", made=START + (n % days) * ss.DAY + 5) for n in range(count)]
    return made, [{**result(value, i["made"] + 9), "won": value > 0} for i in made]


@pytest.mark.parametrize("count, value, edge, passed", [
    (220, 0.5, 0.1, True), (219, 0.5, 0.1, False), (220, -0.5, -1.0, False), (220, 0.5, 0.5, False), (220, 0.0, -1.0, False),
])
def test_a_look_needs_enough_results_a_gain_and_an_edge(count, value, edge, passed):
    made, results = closed_rows(count, value, 100)
    found = ss.look(list(zip(made, results)), {i["id"]: edge for i in made}, START, 365)
    assert found["passed"] is passed and found["closed"] == count


def test_a_look_ignores_what_closed_later():
    made, results = closed_rows(3, 1.0)
    results[2]["closed_at"] = START + 365 * ss.DAY + 1
    results[1]["closed_at"] = START + 365 * ss.DAY
    assert ss.look(list(zip(made, results)), dict.fromkeys(("0000", "0001"), 0), START, 365)["closed"] == 2


def gate_at(days, count=230, value=0.5, looks=()):
    made, results = closed_rows(count, value, 300)
    return ss.gate(made, results, {"x": {}}, {"x": []}, START + days * ss.DAY, START + 100, looks)


def test_the_gate_only_looks_on_the_written_days():
    early = gate_at(367.9)
    assert early["state"] == "recording" and early["looks"] == [] and early["paused"] is False
    assert early["next_look"] == ss.iso_day(START + 365 * ss.DAY)
    found = gate_at(368)
    assert found["state"] == "passed" and [x["day"] for x in found["looks"]] == [365]
    assert found["next_look"] == ss.iso_day(START + 730 * ss.DAY)


def test_the_gate_fails_for_good_after_the_last_look():
    assert gate_at(1097, count=5)["state"] == "recording"
    found = gate_at(1098, count=5)
    assert found["state"] == "failed" and found["next_look"] is None and len(found["looks"]) == 3
    assert gate_at(800, value=-0.5)["paused"] is True


def test_a_look_that_was_made_is_never_made_again():
    old = {"day": 365, "passed": False}
    assert gate_at(400, looks=(old,))["looks"] == [old] and gate_at(400, looks=(old,))["state"] == "recording"


def test_the_random_result_of_a_look_uses_only_what_was_known_then():
    candles = walk(3)
    assert max(ss.known_at(candles, START + 5 * H)) == START + 4 * H
    assert ss.known_at(candles, START) == {}


def test_the_written_sizes_are_the_computed_ones():
    assert {edge: ss.needed(float(edge)) for edge in ss.RULES["size"]["needed"]} == ss.RULES["size"]["needed"]
    assert ss.GATE["min_closed"] >= ss.needed(0.35)


def test_a_worthless_method_rarely_passes():
    rng, passed = random.Random(5), 0
    for _ in range(20):
        made, results = closed_rows(230, 0.0, 300)
        for found in results:
            found["r"] = rng.choice((1.5, -1.0, -1.0))
        passed += ss.look(list(zip(made, results)), dict.fromkeys((i["id"] for i in made), 0.0), START, 365)["passed"]
    assert passed == 0


def test_the_rules_are_read_from_the_file_and_named_by_their_content():
    assert ss.RULES == json.loads(ss.RULES_FILE.read_text(encoding="utf-8")) and len(ss.rules_id()) == 12
    assert fmean(ss.GATE["look_days"]) == 730


def test_an_always_buy_rule_in_a_rising_market_has_no_edge_over_random_days():
    candles = hours(*[(100 * 1.001 ** i, 100 * 1.001 ** (i + 1), 100 * 1.001 ** i, 100 * 1.001 ** (i + 1)) for i in range(40 * 24)])
    slots = [START + d * ss.DAY for d in range(1, 34)]
    mine = []
    for n, slot in enumerate(slots):
        price = candles[slot - H][3]
        made = idea(id=str(n), price=price, entry_low=price, entry_high=price * 1.002, stop=price * 0.9,
                    targets=[price * 1.05], made=slot, until=slot + 120 * H)
        mine.append(ss.score(made, candles)["r"] - ss.random_result(made, candles, slots, ss.end_of(candles))[0])
    assert fmean(mine) == pytest.approx(0, abs=0.02)


@pytest.mark.parametrize("count, value, stop", [(99, -1.0, False), (100, -1.0, True), (100, 1.0, False), (200, 0.0, True)])
def test_the_method_is_dropped_at_a_checkpoint_that_shows_too_little(count, value, stop):
    made, results = closed_rows(count, value, 100)
    assert ss.useless(made, results, START) is stop


def test_a_checkpoint_looks_at_the_first_closed_only():
    made, results = closed_rows(200, 1.0, 100)
    for found in sorted(zip(made, results), key=lambda p: (p[1]["closed_at"], p[0]["id"]))[100:]:
        found[1]["r"] = -5.0
    assert ss.useless(made, results, START) is True
    assert ss.useless(made[:5], results[:5], START) is False
