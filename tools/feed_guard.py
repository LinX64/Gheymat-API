from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import cadence
import feed_sources
import headline_log
import live_guard
import rate_checks
from feed_sources import (
    LIVE_NAME, PRIMARY_NAME, _level, _note_block, _note_clean, _sell_of, _shared_usable, age_seconds,
    core_codes, load_instruments, merge_rates,
)

DIVERGE_CODES = 5
DIVERGE_PCT = 0.03
REPLACE_PCT = 0.05
WILD_FACTOR = 3
HOLD_SECONDS = 900
HOLD_GAP_SECONDS = 600
STALE_CARRY_SECONDS = 1800
GUARD_FILE = "price-guard.enc"
GUARD_INFO = b"price-guard"


def _wild(a: float, b: float) -> bool:
    return max(a, b) > WILD_FACTOR * min(a, b)


def load_guard_state() -> tuple[tuple[Path, tuple[bytes, ...]] | None, dict]:
    state_dir = os.environ.get("GHEYMAT_STATE_DIR")
    if not state_dir:
        return None, {}
    keys = headline_log.state_keys(info=GUARD_INFO)
    if not keys:
        print("price guard: state off (no key)", file=sys.stderr)
        return None, {}
    path, key = Path(state_dir) / GUARD_FILE, keys
    try:
        return (path, key), headline_log.decrypt_row(key, path.read_text(encoding="ascii"))
    except (OSError, UnicodeDecodeError, headline_log.LogError) as e:
        print(f"price guard: state empty ({type(e).__name__})", file=sys.stderr)
        return (path, key), {}


def save_guard_state(store: tuple[Path, tuple[bytes, ...]] | None, state: dict) -> bool:
    if store is None:
        return False
    path, key = store
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(headline_log.encrypt_row(key, state), encoding="ascii")
        os.replace(tmp, path)
    except OSError as e:
        print(f"price guard: state not saved ({type(e).__name__})", file=sys.stderr)
        return False
    return True


def _lone_value_passes(state: dict, code: str, value: float, refs: tuple, hold, now: float,
                       accepted: set | None) -> bool:
    last, _ = refs
    if last is None or any(ref is not None and not _wild(value, ref) for ref in refs):
        return True
    steady = hold is not None and now - hold[2] <= HOLD_GAP_SECONDS \
        and abs(value - hold[0]) <= REPLACE_PCT * hold[0]
    since = hold[1] if steady else now
    state.setdefault(code, {})["hold"] = [value, since, now]
    settled = now - since >= HOLD_SECONDS
    if settled and accepted is not None:
        accepted.add(code)
    return settled


def _nearest_source(levels: dict[str, float], refs: tuple) -> str | None:
    for ref in refs:
        near = {} if ref is None else {n: v for n, v in levels.items() if not _wild(v, ref)}
        if near:
            return min(near, key=lambda n: max(near[n], ref) / min(near[n], ref))
    return None


def price_conflicts(results: list[dict], previous: dict, instruments: list[dict],
                    state: dict, now: float, accepted: set | None = None) -> dict[str, set[str]]:
    rows = {s["source"]: {r["code"]: r for r in s["rates"]} for s in results}
    drops = {}
    for ins in instruments:
        code = ins["code"]
        published = _level(previous.get(code))
        if published is not None and ins.get("bonbast_key") and ins["quote"] == "toman" and not ins.get("computed"):
            state.setdefault(code, {}).setdefault("confirmed", published)
        levels = {n: _level(rows[n][code]) for n in (LIVE_NAME, PRIMARY_NAME) if code in rows.get(n, {})}
        if not levels or None in levels.values():
            continue
        entry = state.get(code, {})
        confirmed, last = entry.get("confirmed"), published
        if last is None and len(levels) == 1:
            last = entry.get("last")
        hold = entry.pop("hold", None)
        if len(levels) == 2 and not _wild(*levels.values()):
            if abs(levels[LIVE_NAME] - levels[PRIMARY_NAME]) <= REPLACE_PCT * levels[PRIMARY_NAME]:
                state.setdefault(code, {})["confirmed"] = levels[PRIMARY_NAME]
            continue
        if len(levels) == 1 and _lone_value_passes(state, code, *levels.values(), (last, confirmed), hold, now, accepted):
            continue
        drops[code] = set(levels) - {_nearest_source(levels, (confirmed, last))}
    return drops


def shared_sells(live: dict, primary: dict) -> dict[str, tuple[dict, dict]]:
    mine = {r["code"]: r for r in primary["rates"]}
    return {r["code"]: (r, mine[r["code"]]) for r in live["rates"]
            if _shared_usable(r) and _shared_usable(mine.get(r["code"]))}


def price_holds(results: list[dict], state: dict, now: float) -> set[str]:
    pair = {s["source"]: s for s in results}
    if LIVE_NAME not in pair or PRIMARY_NAME not in pair:
        return set()
    held = set()
    for code, rows in shared_sells(pair[LIVE_NAME], pair[PRIMARY_NAME]).items():
        live, primary = map(_sell_of, rows)
        entry = state.get(code, {})
        ref = entry.get("confirmed")
        if ref is None or _wild(live, primary):
            continue
        if abs(live - primary) <= REPLACE_PCT * primary:
            entry.pop("split", None)
            continue
        live_nearer = max(live, ref) / min(live, ref) < max(primary, ref) / min(primary, ref)
        since, _ = entry.pop("split", (now, now))
        if live_nearer or since < now:
            entry["split"] = [since, now]
        if live_nearer and now - since < HOLD_SECONDS:
            held.add(code)
    return held


def hold_can_end(now: float) -> bool:
    return cadence.in_day_window(now) and cadence.in_day_window(now + HOLD_SECONDS)


def equal_line(live: dict, primary: dict) -> str:
    pairs = [(a, b) for a, b in shared_sells(live, primary).values() if a["kind"] == "currency"]
    equal = sum((a["buy"], a["sell"]) == (b["buy"], b["sell"]) for a, b in pairs)
    return f"inputs: {equal} of {len(pairs)} shared currencies equal"


def note_carried(state: dict, codes: list[str], now: float) -> int:
    crossed = 0
    for code in codes:
        entry = state.setdefault(code, {})
        total, seen = entry.get("carried", (0, now))
        grown = total + (now - seen if now - seen <= HOLD_GAP_SECONDS else 0)
        entry["carried"] = [grown, now]
        crossed += total <= STALE_CARRY_SECONDS < grown
    return crossed


def check_divergence(live: dict, primary: dict, skip=frozenset()) -> tuple[dict | None, int]:
    mine = {r["code"]: r for r in primary["rates"]}
    far, replace = 0, set()
    for r in live["rates"]:
        other = mine.get(r["code"])
        if r["code"] in skip or not (_shared_usable(r) and _shared_usable(other)):
            continue
        diff = abs(_sell_of(r) - _sell_of(other)) / _sell_of(other)
        if diff >= DIVERGE_PCT:
            far += 1
        if diff > REPLACE_PCT:
            replace.add(r["code"])
    if far >= DIVERGE_CODES:
        return None, 0
    if not replace:
        return live, 0
    trimmed = dict(live, rates=[r for r in live["rates"] if r["code"] not in replace])
    if "observed" in live:
        trimmed["observed"] = {c: v for c, v in live["observed"].items() if c not in replace}
    return trimmed, len(replace)


def count_apart(live: dict, primary: dict) -> int:
    sells = (map(_sell_of, rows) for rows in shared_sells(live, primary).values())
    return sum(abs(a - b) / b >= DIVERGE_PCT for a, b in sells)


def core_fingerprint(primary: dict, instruments: list[dict]) -> str:
    core = core_codes(instruments)
    return rates_fingerprint([r for r in primary["rates"] if r["code"] in core])


def apply_live_first_guards(results: list[dict], now: float,
                            instruments: list[dict] | None = None, skip=frozenset()) -> tuple[list[dict], int]:
    live = next((s for s in results if s["source"] == LIVE_NAME), None)
    primary = next((s for s in results if s["source"] == PRIMARY_NAME), None)
    if live is None or primary is None:
        return results, 0
    checked, replaced = check_divergence(live, primary, skip)
    if checked is None:
        _note_block("diverge", None, now)
        feed_sources._LIVE_RUN.update(outcome="blocked", kind="diverge")
        return [s for s in results if s is not live], 0
    frozen, feed_sources._LIVE_STATE = live_guard.frozen_check(
        feed_sources._LIVE_STATE, rates_fingerprint(live["rates"]),
        core_fingerprint(primary, instruments if instruments is not None else load_instruments()), now)
    if frozen:
        _note_block("frozen", None, now)
        feed_sources._LIVE_RUN.update(outcome="blocked", kind="frozen")
        return [s for s in results if s is not live], 0
    if replaced:
        print(f"live: {replaced} row{'s' if replaced != 1 else ''} replaced", file=sys.stderr)
    return [checked if s is live else s for s in results], replaced


def rates_fingerprint(rates: list[dict]) -> str:
    values = {r["code"]: [r.get("buy"), r.get("sell"), r.get("price")] for r in rates}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]


def _row_hash(r: dict) -> str:
    return hashlib.sha256(json.dumps([r.get("buy"), r.get("sell"), r.get("price")]).encode()).hexdigest()[:12]


def changed_rows_line(previous, rates: list[dict], instruments: list[dict]) -> str:
    prev = previous.get("rates") if isinstance(previous, dict) else None
    if not isinstance(prev, list) or not prev:
        return "Changed rows: n/a (first run)"
    before = {r.get("code"): _row_hash(r) for r in prev if isinstance(r, dict)}
    kinds = {i["code"]: i["kind"] for i in instruments}
    counts = dict.fromkeys(dict.fromkeys(kinds.values()), 0)
    for r in rates:
        if before.get(r["code"]) != _row_hash(r):
            k = kinds.get(r["code"], "other")
            counts[k] = counts.get(k, 0) + 1
    return "Changed rows: " + ", ".join(f"{k} {n}" for k, n in counts.items()) + f" (of {len(rates)})"


def open_guard(last_rows: dict) -> tuple[tuple[Path, tuple[bytes, ...]] | None, dict]:
    store, guard_state = load_guard_state()
    if not guard_state:
        guard_state = {c: {"last": _level(r)} for c, r in last_rows.items() if _level(r) is not None}
    return store, guard_state


def guard_results(results: list[dict], last_rows: dict, instruments: list[dict], guard: tuple,
                  now: float, live_first: bool, accepted: set[str]) -> tuple[list[dict], dict, set[str]]:
    store, guard_state = guard
    conflicts = price_conflicts(results, last_rows, instruments, guard_state, now, accepted)
    held_live = price_holds(results, guard_state, now)
    if not hold_can_end(now):
        held_live = set()
    if not save_guard_state(store, guard_state):
        held_live = set()
    live_kept = {c for c, dropped in conflicts.items() if LIVE_NAME not in dropped}
    pair = {x["source"]: x for x in results}
    both = LIVE_NAME in pair and PRIMARY_NAME in pair
    if both:
        print(equal_line(pair[LIVE_NAME], pair[PRIMARY_NAME]), file=sys.stderr)
        if check_divergence(pair[LIVE_NAME], pair[PRIMARY_NAME], live_kept)[0] is None:
            held_live = set()
    if live_first:
        results, _ = apply_live_first_guards(results, now, instruments, live_kept | held_live)
    elif both:
        print(f"live: {count_apart(pair[LIVE_NAME], pair[PRIMARY_NAME])} codes "
              f"{DIVERGE_PCT:.0%} apart", file=sys.stderr)
    return results, conflicts, held_live


def report_live(live_snap: dict | None, quiet: bool) -> None:
    if live_snap is not None:
        _note_clean()
        print(live_guard.status_line("ok", fp=rates_fingerprint(live_snap["rates"])))
    elif feed_sources._LIVE_RUN["outcome"] is not None:
        print(live_guard.status_line(feed_sources._LIVE_RUN["outcome"], feed_sources._LIVE_RUN["kind"]))
    elif quiet:
        print(live_guard.status_line("quiet"))


def drop_conflicts(results: list[dict], conflicts: dict) -> list[dict]:
    if not conflicts:
        return results
    print(f"price guard: {len(conflicts)} codes", file=sys.stderr)
    return [dict(s, rates=[r for r in s["rates"] if s["source"] not in conflicts.get(r["code"], ())])
            for s in results]


def carry_over(snapshot: dict, previous: dict | None, last_rows: dict, conflicts: dict,
               instruments: list[dict]) -> list[dict]:
    present = {r["code"] for r in snapshot["rates"]}
    carried = [last_rows[c] for c in conflicts if c not in present and _level(last_rows.get(c)) is not None]
    snapshot["rates"] = merge_rates(snapshot["rates"], carried, instruments)
    if carried and snapshot["source"] == "none":
        snapshot["source"] = previous["source"]
    return carried


def guard_computed(computed_rates: list[dict], passed: list[dict], carried: list[dict], last_rows: dict,
                   instruments: list[dict], guard: tuple, now: float, accepted: set[str]) -> list[dict]:
    store, guard_state = guard
    held = price_conflicts([{"source": PRIMARY_NAME, "rates": computed_rates}], last_rows, instruments,
                           guard_state, now, accepted)
    held_rows = [last_rows[c] for c in held if _level(last_rows.get(c)) is not None]
    computed_rates = [r for r in computed_rates if r["code"] not in held]
    for r in passed + computed_rates:
        if _level(r) is not None:
            entry = guard_state.setdefault(r["code"], {})
            entry["last"] = _level(r)
            entry.pop("carried", None)
    carried.extend(held_rows)
    stale = note_carried(guard_state, [r["code"] for r in carried], now)
    save_guard_state(store, guard_state)
    if accepted:
        print(f"::warning::price guard: {len(accepted)} held values accepted")
    if stale:
        print(f"::warning::price guard: {stale} codes carried over {STALE_CARRY_SECONDS // 60} minutes")
    return computed_rates + held_rows


def report_rows(previous: dict | None, snapshot: dict, direct_rates: list[dict], instruments: list[dict]) -> None:
    try:
        print(changed_rows_line(previous, snapshot["rates"], instruments))
    except Exception:
        print("Changed rows: n/a")
    try:
        print(rate_checks.line(previous, direct_rates, age_seconds(previous["fetchedAt"]) if previous else None))
    except Exception:
        print("rates check: n/a")
