#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crypto_markets
import feed_publish
import feed_sources
import gheymat_ai
import gheymat_news
import gheymat_reader
import live_guard
import news_icons
import news_summary
import price_check
import split_checks
from feed_guard import (
    DIVERGE_CODES, DIVERGE_PCT, REPLACE_PCT, carry_over, drop_conflicts, guard_computed, guard_results, open_guard,
    rates_fingerprint, report_live, report_rows,
)
from feed_history import (
    append_intraday, archive_shrank, crypto_prices_for, history_step, known_dates, live_prices_for,
    load_daily,
)
from feed_publish import _open_output, _reader, _writer, load_previous, write, write_pages
from feed_sources import (
    LIVE_NAME, PRIMARY_NAME, _level, add_tickers, age_seconds, collect_planned, combine_sources, compute_rates,
    fetch_hansha, hansha_mark, live_first_active, load_instruments, refresh_pound_rate, utc_now_iso,
)
from gheymat_seal import Sealer, finite, load_published

NEWS_ICON_SECONDS = 30
NEWS_SUMMARY_SECONDS = 35


def enrich_news(out: Path, result, deadline: float) -> None:
    if not result or result.get("skipped"):
        return
    state_dir = os.environ.get("GHEYMAT_STATE_DIR")

    def read_top():
        doc = load_published(out, gheymat_news.LOGICAL, feed_publish.SEALER) or {}
        by_id = {i["id"]: i for i in doc.get("items", [])}
        return doc, [by_id[i] for i in result["top"] if i in by_id]

    if deadline - time.monotonic() > NEWS_ICON_SECONDS:
        try:
            doc, top = read_top()
            cache = news_icons.refresh(state_dir, [i["url"] for i in top], datetime.now(UTC))
            if doc.get("items"):
                write(out / gheymat_news.LOGICAL, gheymat_news.with_icons(doc, cache))
        except Exception as e:
            print(f"news: icons skipped ({type(e).__name__})")
    if deadline - time.monotonic() > NEWS_SUMMARY_SECONDS:
        try:
            news_summary.update(state_dir, read_top()[1], datetime.now(UTC), os.environ)
        except Exception as e:
            print(f"news: summary skipped ({type(e).__name__})")


def news_only(out: Path) -> int:
    feed_publish._DIST_ROOT = out
    feed_publish.SEALER = Sealer.from_env()
    feed_publish.PLAIN_ALSO = os.environ.get("GHEYMAT_PLAIN", "1") == "1"
    if feed_publish.SEALER is None:
        print("news: no sealing keys; nothing to refresh", file=sys.stderr)
        return 4
    deadline = time.monotonic() + float(os.environ.get("GHEYMAT_NEWS_SECONDS") or 150)
    before = gheymat_news.last_check(load_published(out, gheymat_news.LOGICAL, feed_publish.SEALER))
    try:
        result = gheymat_news.publish(lambda logical, obj: write(out / logical, obj),
                                      lambda logical: load_published(out, logical, feed_publish.SEALER), archive_root=out)
        enrich_news(out, result, deadline)
        after = gheymat_news.last_check(load_published(out, gheymat_news.LOGICAL, feed_publish.SEALER))
    except Exception as e:
        print(f"news: refresh failed ({type(e).__name__})", file=sys.stderr)
        return 5
    print("news: refreshed" if after is not None and (before is None or after > before) else "news: unchanged")
    return 0


def notify(out: Path) -> int:
    feed_publish.SEALER = gheymat_reader.Reader.from_env()
    state_dir = os.environ.get("GHEYMAT_STATE_DIR") or None
    snapshot = load_published(out, "v1/latest", feed_publish.SEALER)
    try:
        import live_notify
        live_notify.run(os.environ, state_dir, snapshot["rates"], load_daily(out),
                        gheymat_ai.default_today().isoformat(), snapshot["fetchedAt"],
                        load_doc=lambda logical: load_published(out, logical, feed_publish.SEALER))
    except Exception as e:
        print(f"live-notify: failed ({type(e).__name__})")
    try:
        import telegram_rates
        telegram_rates.run(os.environ, state_dir, snapshot["rates"], datetime.now(UTC),
                           observed_at=snapshot["fetchedAt"])
    except Exception as e:
        print(f"telegram-rates: failed ({type(e).__name__})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    ap.add_argument("--history", action="store_true", help="fill missing recent days from the archive and rewrite v1/history/*")
    ap.add_argument("--backfill", type=int, default=0, help="also fetch N older archive days (chunked backfill to 2012-10-09)")
    ap.add_argument("--pace", type=float, default=2.5, help="seconds between archive requests")
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--ai", action="store_true", help="also publish the Pro AI documents (v1/ai/*); never blocks prices")
    ap.add_argument("--mark", action="store_true", help="print the primary source's newest observation time and exit")
    ap.add_argument("--defer-news", action="store_true", help="re-seal the published news without refreshing it")
    ap.add_argument("--news-only", action="store_true", help="refresh only the news document in --out and exit")
    ap.add_argument("--notify", action="store_true", help="send the messages for the documents already in --out and exit")
    ap.add_argument("--split-check", action="store_true", help="print whether the price sources agreed")
    args = ap.parse_args()
    if args.notify:
        return notify(Path(args.out))
    if args.mark:
        mark = hansha_mark(fetch_hansha(requests.Session()))
        if mark is None:
            return 1
        print(mark)
        return 0
    if args.news_only:
        return news_only(Path(args.out))
    state_path = os.environ.get("GHEYMAT_LIVE_STATE")
    feed_sources._LIVE_STATE = live_guard.load_state(state_path, time.time())
    try:
        return _publish(args)
    finally:
        live_guard.save_state(state_path, feed_sources._LIVE_STATE)


def write_crypto_markets(out: Path, session: requests.Session, snapshot: dict, usd_prices: dict,
                         ticker_stats: tuple[dict, dict]) -> None:
    usdt_toman = next((r.get("price") for r in snapshot["rates"] if r["code"] == "usdt" and r["quote"] == "toman"), None)
    try:
        markets = crypto_markets.build(usd_prices, ticker_stats, usdt_toman, utc_now_iso())
    except (ValueError, OverflowError, ArithmeticError) as e:
        print(f"markets: skipped: {type(e).__name__}")
        markets = None
    if markets:
        try:
            markets = crypto_markets.with_caps(markets, os.environ.get("GHEYMAT_STATE_DIR"), session,
                                               os.environ.get("MARKET_CAPS_KEY", ""), time.time())
        except Exception as e:
            print(f"market-cap: skipped: {type(e).__name__}")
        write(out / crypto_markets.LOGICAL, markets)


def ai_step(out: Path, daily: dict, sampled: dict, snapshot: dict, instruments: list[dict], refresh_news: bool) -> None:
    live_prices = live_prices_for(sampled["rates"], daily)
    gheymat_ai.run_step(daily, _writer(out), _reader(out),
                        signals_http=requests.Session(), archive_root=out,
                        refresh_news=refresh_news,
                        live_prices={**crypto_prices_for(snapshot["rates"]), **live_prices},
                        crypto_codes=[i["code"] for i in instruments if i["kind"] == "crypto"])
    if os.environ.get("GHEYMAT_STATE_DIR"):
        with contextlib.suppress(Exception):
            import live_close
            live_close.day_hook(os.environ, datetime.now(UTC), live_prices, print)


def markets_step(out: Path, state_dir: str | None) -> None:
    try:
        import gheymat_markets
        gheymat_markets.publish(_reader(out), _writer(out), state_dir)
    except Exception as e:
        print(f"markets: skipped: {type(e).__name__}")
    invest_step(out, state_dir)


def suggestion_step(out: Path, state_dir: str | None, load=None) -> None:
    try:
        import suggestion_docs
        suggestion_docs.publish(out, state_dir, _writer(out), feed_publish.SEALER, load)
    except Exception as e:
        print(f"invest: skipped: {type(e).__name__}")


def invest_step(out: Path, state_dir: str | None) -> None:
    suggestion_step(out, state_dir)
    try:
        import invest_markets
        invest_markets.publish(out, state_dir, _reader(out), _writer(out), feed_publish.SEALER)
    except Exception as e:
        print(f"invest markets: skipped: {type(e).__name__}")


def documents_step(out: Path, state_dir: str | None, slow: bool) -> None:
    if slow:
        markets_step(out, state_dir)
    elif state_dir:
        suggestion_step(out, state_dir, _reader(out))


def metals_step(out: Path, state_dir: str | None, sampled: dict, daily: dict) -> None:
    with contextlib.suppress(Exception):
        import metal_closes
        metal_closes.run(state_dir, sampled["rates"], datetime.now(UTC), _reader(out), _writer(out),
                         known=set(daily["codes"]))


def write_health(out: Path, snapshot: dict, counts: dict, fingerprint: str, daily: dict, computed: bool) -> None:
    write(out / "health", {
        "ok": True, "lastFetchAt": snapshot["fetchedAt"],
        "ageSeconds": round(max(0.0, age_seconds(snapshot["fetchedAt"])), 1), "consecutiveFailures": 0,
        "proxyPool": {"size": 0, "healthy": 0, "inUse": None, "enabled": False, "paidConfigured": False},
        "seq": snapshot["seq"], "source": snapshot["source"], "sources": counts, "mode": "static",
        "fingerprint": fingerprint,
        "archiveDays": len(known_dates(daily)),
        "converter": {"fetchedAt": utc_now_iso() if computed else None,
                      "ageSeconds": 0.0 if computed else None, "stale": not computed},
    })


def refusal(snapshot: dict, out: Path, daily: dict) -> int | None:
    if len(snapshot["rates"]) < feed_sources.MIN_DIRECT:
        print(f"only {len(snapshot['rates'])} rates from all sources; refusing to publish", file=sys.stderr)
        return 2
    shrank = archive_shrank(out, daily)
    if shrank is not None:
        print(f"archive state shrank from {shrank[0]} to {shrank[1]} days; refusing to publish", file=sys.stderr)
        return 3
    return None


def report_splits(wanted: bool, results: list[dict]) -> None:
    if not wanted:
        return
    try:
        levels = {s["source"]: {r["code"]: _level(r) for r in s["rates"]} for s in results}
        live, primary = levels.get(LIVE_NAME, {}), levels.get(PRIMARY_NAME, {})
        gaps = [abs(live[c] - primary[c]) / primary[c] for c in live.keys() & primary.keys() if live[c] and primary[c]]
        apart = any(g > REPLACE_PCT for g in gaps) or sum(g >= DIVERGE_PCT for g in gaps) >= DIVERGE_CODES
        print(split_checks.output_line(bool(gaps), apart))
    except Exception as e:
        print(f"split check: failed: {type(e).__name__}")
        print(split_checks.output_line(False, False))


def _publish(args) -> int:
    out = Path(args.out)
    _open_output(out)
    instruments = load_instruments()
    session = requests.Session()
    now = time.time()
    quiet = live_first_active(now) and live_guard.is_quiet(feed_sources._LIVE_STATE, now)
    collected, live_first = collect_planned(session, instruments, now, quiet)
    previous, last_rows = load_previous(out)
    guard = open_guard(last_rows)
    accepted: set[str] = set()
    results, conflicts, held_live = guard_results(collected, last_rows, instruments, guard, now, live_first, accepted)
    live_snap = next((s for s in results if s["source"] == LIVE_NAME), None)
    if live_snap is not None:
        conflicts.update({c: {PRIMARY_NAME} for c in held_live})
    report_live(live_snap, quiet)
    report_splits(args.split_check, collected)
    results = drop_conflicts(results, conflicts)
    snapshot, counts, observed = combine_sources(results, instruments, live_first=live_first)
    passed = list(snapshot["rates"])
    carried = carry_over(snapshot, previous, last_rows, conflicts, instruments)
    daily = load_daily(out)
    refused = refusal(snapshot, out, daily)
    if refused:
        return refused
    fingerprint = rates_fingerprint(snapshot["rates"])
    computed_rates = compute_rates(session, results, snapshot, conflicts, instruments, quiet)
    computed_rates = guard_computed(computed_rates, passed, carried, last_rows, instruments, guard, now, accepted)
    direct_rates = snapshot["rates"]
    usd_prices, ticker_stats = add_tickers(session, snapshot, computed_rates, conflicts, instruments)
    report_rows(previous, snapshot, direct_rates, instruments)
    snapshot = finite(snapshot)
    write(out / "v1" / "latest", snapshot)
    write(out / "v1" / "instruments", instruments)
    write_crypto_markets(out, session, snapshot, usd_prices, ticker_stats)
    write_pages(out)
    print(f"latest: {len(snapshot['rates'])} rates ({' + '.join(str(v) for v in counts.values())} + {len(computed_rates)} computed), "
          f"observed {snapshot['fetchedAt']}, "
          f"fp {fingerprint}")
    sampled = dict(snapshot, rates=[r for r in snapshot["rates"] if r not in carried])
    print(f"intraday: {append_intraday(out, sampled, observed, live_snap["fetchedAt"] if (live_first and live_snap) else None)} files updated")
    state_dir = os.environ.get("GHEYMAT_STATE_DIR") or None
    check = price_check.start(os.environ) if args.history else None
    if args.history and not quiet:
        refresh_pound_rate(session, os.environ.get("GHEYMAT_STATE_DIR"), now)
    if args.history or args.backfill:
        history_step(args, out, session, daily, instruments, usd_prices, quiet)
    if args.ai:
        ai_step(out, daily, sampled, snapshot, instruments, not args.defer_news)
    documents_step(out, state_dir, args.history and not quiet)
    metals_step(out, state_dir, sampled, daily)
    write_health(out, snapshot, counts, fingerprint, daily, bool(computed_rates))
    price_check.finish(check, sampled["rates"], observed, os.environ)
    return 0


if __name__ == "__main__":
    sys.exit(main())
