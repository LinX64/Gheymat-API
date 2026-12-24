import json
import math
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "research")]
import closed_hours as ch
import gheymat_forecast as fc

END = date(2026, 12, 23)


def stamp(*parts):
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


def flat_candles(first, last, price=2000.0):
    return [(t, price) for t in range(int(first), int(last), ch.HOUR)]


def made_up(beta, days=1100, seed=1):
    rng = random.Random(seed)
    start = int(stamp(2023, 12, 1))
    level, candles = math.log(2000), []
    for i in range((days + 60) * 24):
        level += rng.gauss(0, 0.002)
        candles.append((start + i * ch.HOUR, math.exp(level)))
    world = ch.World(candles)
    first = END - timedelta(days=days)
    series = {code: {} for code in (*fc.COINS, "usd")}
    price = dict.fromkeys(series, 1_000_000.0)
    last = None
    for i in range(days + 1):
        day = first + timedelta(days=i)
        if day.weekday() != fc.FRIDAY:
            if last:
                moved = world.move(ch.at(last, ch.CURRENCY_CLOSE), ch.at(day, ch.FORECAST_TIME))
                for code in series:
                    price[code] *= math.exp(beta * moved + rng.gauss(0, 0.002))
            last = day
        for code in series:
            series[code][day.isoformat()] = [None, round(price[code])]
    live = {code: [(ch.at(day, (hour, 0)), series["emami"][day.isoformat()][1] + hour)
                   for day in (END - timedelta(days=n) for n in range(30)) for hour in (9, 16)]
            for code in ch.LIVE_CODES}
    return {"codes": series, "world": candles, "live": live}


@pytest.fixture(scope="module")
def strong():
    return made_up(1.0)


def test_the_forecast_moment_follows_local_summer_time():
    assert ch.at(date(2022, 6, 1), (3, 30)) == stamp(2022, 5, 31, 23, 0)
    assert ch.at(date(2023, 6, 1), (3, 30)) == stamp(2023, 6, 1, 0, 0)
    assert ch.at(date(2023, 6, 1), (24, 0)) == stamp(2023, 6, 1, 20, 30)


def test_only_finished_candles_count():
    now = stamp(2026, 6, 1, 0, 0)
    world = ch.World([(now - 2 * ch.HOUR, 10.0), (now - ch.HOUR, 11.0), (now, 99.0)])
    assert world.price(now) == 11.0
    assert world.price(now - 1) == 10.0
    assert world.price(now - ch.HOUR - 1) is None
    assert ch.World([(now, 1.0)]).price(now + ch.HOUR + ch.MAX_CANDLE_AGE + 1) is None


def test_carried_days_and_fridays_are_not_sessions():
    codes = {"usd": {"2026-12-09": [1, 2], "2026-12-10": [1, 3], "2026-12-11": [1, 4], "2026-12-12": [1, 4],
                     "2026-12-13": [1, 4]},
             "eur": {"2026-12-09": [1, 2], "2026-12-10": [1, 2], "2026-12-11": [1, 2], "2026-12-12": [1, 2],
                     "2026-12-13": [1, 5]}}
    assert ch.session_days(codes) == [date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 13)]


def test_the_move_spans_the_whole_closure():
    prices = {date(2026, 12, 10): 100.0, date(2026, 12, 12): 110.0}
    start, end = stamp(2026, 12, 1), stamp(2026, 12, 14)
    candles = [(t, 2000.0 if t < stamp(2026, 12, 11, 12) else 2200.0) for t, _ in flat_candles(start, end)]
    pair, = ch.daily_pairs(prices, sorted(prices), ch.World(candles), ch.COIN_CLOSE)
    assert pair["world"] == pytest.approx(math.log(1.1)) and pair["local"] == pytest.approx(math.log(1.1))


def test_a_price_that_moves_on_a_closed_day_is_the_newer_close():
    thursday, friday, saturday = (date(2026, 12, d) for d in (10, 11, 12))
    sessions = [thursday, saturday]
    assert ch.last_close({thursday: 1.0, friday: 1.0, saturday: 2.0}, sessions, saturday) == thursday
    assert ch.last_close({thursday: 1.0, friday: 1.5, saturday: 2.0}, sessions, saturday) == friday
    assert ch.last_close({thursday: 1.0}, sessions, thursday) is None


def test_the_live_start_is_the_last_known_price():
    thursday, saturday = date(2026, 12, 10), date(2026, 12, 12)
    late, friday = ch.at(thursday, (23, 30)), ch.at(date(2026, 12, 11), (12, 0))
    moment = ch.at(saturday, ch.FORECAST_TIME)
    points = [(late, 5.0), (friday, 5.0), (moment + 1, 9.0)]
    assert ch.live_basis(points, "gram", thursday, moment) == (late, 5.0)
    assert ch.live_basis(points, "emami", thursday, moment) == (ch.at(thursday, ch.COIN_CLOSE), 5.0)
    assert ch.live_basis([(late, 5.0), (friday, 6.0)], "gram", thursday, moment) == (friday, 6.0)
    assert ch.live_basis([(friday, 6.0)], "gram", thursday, moment) is None


def test_beta_uses_earlier_days_only_and_is_shrunk():
    days = [END - timedelta(days=100 - i) for i in range(100)]
    pairs = [{"day": d, "world": 0.01, "local": 0.01} for d in days]
    betas = ch.Betas(pairs)
    assert betas.before(days[ch.BURN_IN - 1]) is None
    assert betas.before(days[ch.BURN_IN]) == pytest.approx(ch.BURN_IN / (ch.BURN_IN + ch.SHRINK))
    pairs[80]["local"] = 0.2
    changed = ch.Betas(pairs)
    assert changed.before(days[80]) == betas.before(days[80])
    assert changed.before(days[81]) != betas.before(days[81])


def forecasts(data, day):
    codes, world = data["codes"], ch.World(data["world"])
    sessions = ch.session_days({c: codes[c] for c in fc.COINS})
    closes = fc.clean_series(ch.gheymat_ai.points_from_series(codes["emami"]))
    pairs = ch.daily_pairs(dict(closes), sessions, world, ch.COIN_CLOSE)
    betas = ch.Betas(pairs)
    daily = next(r for r in ch.next_day_rows("emami", pairs, betas) if r["day"] == day)
    weekly = next(r for r in ch.weekly_rows("emami", fc.Series(closes), sessions, world, betas, ch.COIN_CLOSE)
                  if r["week"] == day)
    return daily["basis"], daily["beta"], daily["bands"], weekly["basis"], weekly["beta"], weekly["bands"]


def test_nothing_after_the_forecast_moment_changes_a_forecast(strong):
    saturday = date(2026, 11, 28)
    moment = ch.at(saturday, ch.FORECAST_TIME)
    before = forecasts(strong, saturday)
    later = {**strong, "world": [(t, p * 1.3 if t + ch.HOUR > moment else p) for t, p in strong["world"]],
             "codes": {c: {d: [None, v[1] * (1.1 if d >= saturday.isoformat() else 1)] for d, v in s.items()}
                       for c, s in strong["codes"].items()}}
    assert forecasts(later, saturday) == before
    last = {**strong, "world": [(t, p * 1.01 if t + ch.HOUR == moment else p) for t, p in strong["world"]]}
    assert forecasts(last, saturday)[2] != before[2] and forecasts(last, saturday)[5] != before[5]


def part(gain, low):
    return {"gains": {"middleVsnoChange": {"gain": gain, "low": low}}}


def test_the_verdict_needs_both_periods():
    assert ch.verdict(part(0.1, 0.01), part(0.01, -1))
    assert not ch.verdict(part(0.1, 0.0), part(0.01, 0.01))
    assert not ch.verdict(part(0.1, 0.01), part(0.0, 0.0))


def test_a_planted_effect_is_found(strong):
    out = json.loads(json.dumps(ch.study(strong), default=str))
    for question in ("nextDay", "weekly"):
        assert out["primary"][question]["recent"]["weeks"] == ch.RECENT_WEEKS
    assert out["primary"]["nextDay"]["passes"] is True
    assert out["primary"]["nextDay"]["earlier"]["sign"]["share"] > 0.6
    assert out["currencies"]["nextDay"]["earlier"]["codes"] == ["usd"]
    assert out["live"]["gram"]["days"] > 20 and set(out["live"]["gram"]) >= {"first", "close"}


def test_no_effect_does_not_pass():
    out = ch.study(made_up(0.0, seed=3))
    assert out["primary"]["nextDay"]["passes"] is False


def test_a_price_that_never_moves_does_not_stop_the_study(strong):
    codes = {**strong["codes"], "gerami": {d: [None, 5000] for d in strong["codes"]["gerami"]}}
    out = ch.study({**strong, "codes": codes})
    assert out["primary"]["nextDay"]["byCode"]["gerami"]["recent"]["gains"]["middleVsnoChange"]["gain"] is None


def test_repeated_days_keep_the_move_that_built_up():
    first, repeated, opened = (date(2026, 12, d) for d in (7, 8, 9))
    prices = {first: 100.0, repeated: 100.0, opened: 110.0}
    world = ch.World([(t, 2000.0 if t < ch.at(repeated, (0, 0)) else 2200.0)
                      for t, _ in flat_candles(stamp(2026, 12, 1), stamp(2026, 12, 12))])
    pairs = ch.daily_pairs(prices, [first, opened], world, ch.COIN_CLOSE, [repeated, opened])
    assert [p["day"] for p in pairs] == [repeated, opened]
    assert pairs[1]["last"] == first and pairs[1]["world"] == pytest.approx(math.log(1.1))


def test_the_weekly_shift_is_also_scored_around_no_change():
    row = {"beta": 0.5, "world": 0.02, "bands": {"shift": [9] * 3, "default": [8] * 3, "noChange": [-0.1, 0.0, 0.1]}}
    out, = ch.around_no_change([row])
    assert out["bands"] == {"shift": pytest.approx([-0.09, 0.01, 0.11]), "noChange": [-0.1, 0.0, 0.1]}


def test_the_rehearsal_keeps_no_result(strong):
    assert ch.rehearse(strong) == {}


def test_the_check_reports_no_forecast_error(strong):
    body = ch.check(strong)
    assert set(body) == {"weekdays", "fridays", "history", "world", "timing", "liveDays"}
    assert body["weekdays"]["Fri"]["changed"] == 0


def test_a_failed_page_stops_the_download():
    class Reply:
        status_code = 429

    class Http:
        def get(self, *_, **__):
            return Reply()

    with pytest.raises(RuntimeError):
        ch.fetch_world(Http(), ch.CANDLES_FROM.timestamp() + 1, lambda _: None)


def test_the_log_shows_only_a_status(tmp_path, monkeypatch, strong):
    monkeypatch.chdir(tmp_path)
    source, lines = tmp_path / "in.json", []
    source.write_text(json.dumps(strong))
    key = "CQ" + "A" * 41 + "="
    assert ch.main(["check", str(source)], {ch.OWNER_KEY: key}, lines.append) == 0
    assert lines[0].startswith("study: check sealed 1 seconds ") and len(lines) == 1
    assert (tmp_path / ".study-out/check/owner/result.bin").is_file()
    source.write_text("{}")
    assert ch.main(["run", str(source)], {}, lines.append) == 1
    assert lines[1] == "study: failed (KeyError)" and lines[2].startswith("study: run sealed 0 ")


def test_the_workflow_is_off_and_seals_to_the_owner_only():
    text = (ROOT / ".github/workflows/closed-hours.yml").read_text()
    assert 'REHEARSE: "off"' in text and 'RUN: "off"' in text
    assert "STUDY_PUBKEY" not in text
