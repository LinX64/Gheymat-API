import json

import live_guard as lg


def saved(tmp_path, raw, now=100000):
    path = tmp_path / "state.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return lg.load_state(str(path), now)


def test_http_400_is_the_first_failing_status():
    assert lg.classify_response(399, "", None) == ("ok", None, None)
    assert lg.classify_response(400, "", None) == ("failed", "status", None)


def test_a_missing_body_is_not_a_challenge():
    assert lg.classify_response(200, None, None) == ("ok", None, None)


def test_a_non_finite_number_in_saved_state_only_resets_itself(tmp_path):
    state = saved(tmp_path, {"quiet_until": float("inf"), "live_fp": "abc"})
    assert state["quiet_until"] == 0
    assert state["live_fp"] == "abc"


def test_saved_times_are_clamped_to_zero_without_a_clock(tmp_path):
    assert saved(tmp_path, {"clean_since": 50}, now=None)["clean_since"] == 0


def test_saved_fingerprint_is_cut_at_200_characters(tmp_path):
    assert saved(tmp_path, {"live_fp": "a" * 300})["live_fp"] == "a" * 200


def test_an_unresolvable_path_is_unsafe():
    assert lg._unsafe_path("bad\0path") is True


def test_first_block_without_a_cool_down_starts_at_fifteen_minutes():
    out = lg.record_block({}, 1000, "status", None)
    assert out["quiet_until"] == 1900
    assert out["cool"] == 1800


def test_an_unknown_cool_down_restarts_at_the_first_step():
    assert lg.record_block({"cool": 5}, 1000, "status", None)["cool"] == 900


def test_first_clean_run_keeps_the_cool_down():
    out = lg.record_clean({"cool": 3600}, 100000)
    assert out["cool"] == 3600
    assert out["clean_since"] == 100000


def test_primary_marks_stop_at_sixteen():
    state = lg.new_state()
    for n in range(20):
        _, state = lg.frozen_check(state, "same", f"m{n}", 1000 + n)
    assert len(state["primary_marks"]) == 16
