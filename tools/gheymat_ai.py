from __future__ import annotations

import os
import time
from datetime import UTC, datetime

import archive_store
import forecast_confidence
import forecast_track
import gheymat_blend
import gheymat_forecast as fc
import gheymat_news
import gheymat_signals
import metal_closes
import news_archive
import news_icons
import news_summary
import signal_shadow
from times import TEHRAN, iso
from values import is_price

BUDGET_SECONDS = 120.0
CRYPTO_BUDGET_SECONDS = 60.0
CRYPTO_MIN_PRICE = 0.01
PEGGED = frozenset({"usdc"})
BRIEF_NEWS_CARDS = 3
BRIEF_ICON_ROOM = 48 * 1024
CARD_PRIORITY = ("usd", "eur", "gram", "emami", "gbp", "aed", "try", "usdt", "btc")
SHARP_MOVE = 0.03
WEEK_ENTRIES = 7
RECORD_MIN_CLOSES = 250
MOVE_SENTENCES = {
    "usd": {
        "record": ("The dollar closed at a record high.", "دلار در بالاترین قیمت پایانی خود بسته شد."),
        "rose": ("The dollar rose sharply this week.", "دلار این هفته به‌شدت بالا رفت."),
        "fell": ("The dollar fell sharply this week.", "دلار این هفته به‌شدت پایین آمد."),
    },
    "gram": {
        "record": ("Gold (18k, per gram) closed at a record high.", "طلای ۱۸ عیار در بالاترین قیمت پایانی خود بسته شد."),
        "rose": ("Gold (18k, per gram) rose sharply this week.", "طلای ۱۸ عیار این هفته به‌شدت بالا رفت."),
        "fell": ("Gold (18k, per gram) fell sharply this week.", "طلای ۱۸ عیار این هفته به‌شدت پایین آمد."),
    },
    "emami": {
        "record": ("The Emami coin closed at a record high.", "سکه امامی در بالاترین قیمت پایانی خود بسته شد."),
        "rose": ("The Emami coin rose sharply this week.", "سکه امامی این هفته به‌شدت بالا رفت."),
        "fell": ("The Emami coin fell sharply this week.", "سکه امامی این هفته به‌شدت پایین آمد."),
    },
}
MOVE_CODES = ("usd", "gram", "emami")
MAX_MOVE_SENTENCES = 2
FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def tehran_today(now: datetime):
    return now.astimezone(TEHRAN).date()


def default_today(now: datetime | None = None):
    return tehran_today(now or datetime.now(UTC))


def points_from_series(series: dict) -> list[dict]:
    points = []
    for day in sorted(series):
        buy, sell = series[day]
        price = sell if sell is not None else buy
        if is_price(price):
            points.append({"date": day, "price": float(price)})
    return points


def brief_text(count: int) -> tuple[str, str]:
    en = f"Next-week estimates are ready for {count} currencies."
    fa = f"برآورد هفته بعد برای {count} ارز آماده است.".translate(FA_DIGITS)
    return en, fa


def last_change(points: list[dict]) -> float:
    if len(points) < 2 or not points[-2]["price"]:
        return 0.0
    return abs(points[-1]["price"] - points[-2]["price"]) / points[-2]["price"]


def card_order(codes: list[str], changes: dict) -> list[str]:
    fixed = [c for c in CARD_PRIORITY if c in codes]
    rest = sorted((c for c in codes if c not in CARD_PRIORITY), key=lambda c: (-changes.get(c, 0.0), c))
    return fixed + rest


def price_move(points: list[dict]) -> str | None:
    if len(points) < 2:
        return None
    prices = [p["price"] for p in points]
    last = prices[-1]
    if len(prices) >= RECORD_MIN_CLOSES and last > max(prices[:-1]):
        return "record"
    if len(prices) > WEEK_ENTRIES:
        earlier = prices[-1 - WEEK_ENTRIES]
        if last >= earlier * (1 + SHARP_MOVE):
            return "rose"
        if last <= earlier * (1 - SHARP_MOVE):
            return "fell"
    return None


def move_points(code: str, daily: dict, load_doc) -> list[dict]:
    points = points_from_series(daily.get("codes", {}).get(code, {}))
    if points:
        return points
    doc = load_doc(f"v1/history/{code}")
    rows = doc.get("points") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return []
    return [{"date": r["date"], "price": float(r["price"])} for r in rows
            if isinstance(r, dict) and isinstance(r.get("date"), str) and isinstance(r.get("price"), (int, float)) and r["price"] > 0]


def brief_summary(state_dir, previous, now: datetime, env=None) -> dict:
    previous = previous if isinstance(previous, dict) else {}
    summary = news_summary.current(state_dir, now, previous.get("summary"), env)
    if summary is None:
        return {}
    cache = {**(previous.get("icons") or {}), **news_icons.load(state_dir)}
    points, icons = news_icons.attach(summary["points"], cache, BRIEF_ICON_ROOM)
    return {"summary": {**summary, "points": points}, **({"icons": icons} if icons else {})}


def safe_summary(state_dir, previous, now: datetime, log, env=None) -> dict:
    try:
        return brief_summary(state_dir, previous, now, env)
    except Exception as e:
        log(f"ai: brief summary skipped: {type(e).__name__}")
        return {}


def publish_coins(track_state, state_dir, write_doc, today, generated_at: str, log) -> None:
    if not (fc.COIN_SEALING_ENABLED or fc.COIN_FORECASTS_ENABLED):
        return
    try:
        points = metal_closes.joined(state_dir, today.isoformat(), log)
        forecast_track.seal_coins(track_state, points, today, generated_at, log)
        fc.publish_coin_forecasts(points, write_doc, today, generated_at)
    except Exception as e:
        log(f"ai: coins skipped: {type(e).__name__}")


def forecast_points(code: str, is_crypto: bool, daily: dict, load_doc) -> list[dict]:
    if is_crypto:
        return [{"date": p["date"], "price": p["price"]}
                for p in (load_doc(f"v1/history/{code}") or {}).get("points", [])
                if "date" in p and "price" in p]
    return points_from_series(daily["codes"][code])


def reseal_forecast(logical: str, previous: dict, live, track_state, write_doc, log) -> None:
    confidence = forecast_confidence.safe_confidence(previous, live, previous, log)
    reused = previous
    if confidence is not None and confidence != previous.get("confidence"):
        reused = {**previous, "confidence": confidence}
    write_doc(logical, reused)
    forecast_track.record_forecast(track_state, reused, log)


def move_sentences(daily: dict, load_doc) -> tuple[list[str], list[str]]:
    en_parts, fa_parts = [], []
    for code in MOVE_CODES:
        move = price_move(move_points(code, daily, load_doc))
        if move and len(en_parts) < MAX_MOVE_SENTENCES:
            en_parts.append(MOVE_SENTENCES[code][move][0])
            fa_parts.append(MOVE_SENTENCES[code][move][1])
    return en_parts, fa_parts


def brief_document(published: list[str], crypto: list[str], changes: dict, moves: tuple[list[str], list[str]],
                   news_ids, extra: dict, now: datetime) -> dict:
    featured = [c for c in published if c not in crypto]
    en, fa = brief_text(len(featured))
    en_parts, fa_parts = moves
    if en_parts:
        en, fa = " ".join(en_parts + [en]), " ".join(fa_parts + [fa])
    cards = [{"kind": "forecast", "code": c} for c in card_order(featured, changes)] + [{"kind": "news", "id": i} for i in list(news_ids)[:BRIEF_NEWS_CARDS]]
    return {"generatedAt": iso(now), "en": en, "fa": fa, "cards": cards, "forecastCodes": published, **extra}


def kept_brief(previous, brief: dict) -> dict:
    if isinstance(previous, dict) and all(
            previous.get(k) == brief.get(k) for k in ("en", "fa", "cards", "forecastCodes", "summary", "icons")):
        return previous
    return brief


def reusable(previous, last: dict, accepted, today) -> bool:
    return (fc.basis_is_fresh(fc.date.fromisoformat(last["date"]), today) and isinstance(previous, dict)
            and previous.get("method") in accepted
            and previous.get("basis") == {"date": last["date"], "price": last["price"]})


def unfit_reason(code: str, points: list) -> str | None:
    if code in PEGGED:
        return "pegged"
    return "below-display-precision" if points[-1]["price"] < CRYPTO_MIN_PRICE else None


def publish(daily: dict, write_doc, load_doc, now: datetime | None = None,
            budget_seconds: float = BUDGET_SECONDS, clock=time.monotonic, news_ids=(), signal_ctx=None,
            archive_root=None, log=print, live_prices=None, env=None, crypto_codes=()) -> dict:
    now = now or datetime.now(UTC)
    started = clock()
    today = default_today(now)
    generated_at = iso(now)
    published, resealed, withheld, changes = [], 0, {}, {}
    accepted = gheymat_blend.expected_methods(signal_ctx)
    track_state = forecast_track.open_state(archive_root, log, env)
    currencies = sorted(daily.get("codes", {}))
    crypto = [c for c in sorted(crypto_codes) if c not in currencies]
    crypto_started = None
    for code in currencies + crypto:
        is_crypto = code in crypto
        if is_crypto and crypto_started is None:
            crypto_started = clock()
        limit = CRYPTO_BUDGET_SECONDS if is_crypto else budget_seconds
        over = clock() - (crypto_started if is_crypto else started) > limit
        points = forecast_points(code, is_crypto, daily, load_doc)
        forecast_track.score_code(track_state, code, points, log)
        if over:
            withheld[code] = "budget"
            continue
        if not points:
            continue
        if is_crypto and (reason := unfit_reason(code, points)):
            withheld[code] = reason
            continue
        if not is_crypto:
            changes[code] = last_change(points)
        logical = f"v1/ai/forecast/{code}"
        previous = load_doc(logical)
        last = points[-1]
        if reusable(previous, last, accepted, today):
            reseal_forecast(logical, previous, (live_prices or {}).get(code), track_state, write_doc, log)
            published.append(code)
            resealed += 1
            continue
        doc, reason = fc.build_forecast(code, points, today, generated_at, history_close=last,
                                        signal_ctx=None if is_crypto else signal_ctx)
        if doc is None:
            withheld[code] = reason
            continue
        doc["track"] = [] if is_crypto else forecast_track.build_track(track_state, code, points, previous, log)
        doc["confidence"] = forecast_confidence.safe_confidence(
            doc, (live_prices or {}).get(code), previous, log) or {"level": "normal", "reasons": []}
        write_doc(logical, doc)
        forecast_track.record_forecast(track_state, doc, log)
        published.append(code)
    publish_coins(track_state, archive_root, write_doc, today, generated_at, log)
    forecast_track.flush(track_state, log)
    moves = move_sentences(daily, load_doc)
    previous_brief = load_doc("v1/ai/brief")
    extra = safe_summary(archive_root, previous_brief, now, log, env)
    write_doc("v1/ai/brief", kept_brief(
        previous_brief, brief_document(published, crypto, changes, moves, news_ids, extra, now)))
    return {"published": published, "rebuilt": len(published) - resealed, "resealed": resealed, "withheld": withheld}


def signal_context(http, archive_root, now: datetime | None = None, log=print):
    try:
        today = default_today(now)
        series = gheymat_signals.load_signals(http, today, log)
        records = archive_store.load(archive_root, news_archive.NAME, log) if archive_root is not None else []
        ctx = gheymat_blend.Context(series, today, records)
    except Exception as e:
        log(f"ai: signals unavailable, baseline only: {type(e).__name__}")
        return None
    return ctx if (ctx.obs or ctx.news) else None


def run_news(write_doc, load_doc, now: datetime | None = None, log=print, env=None, http=None, archive_root=None,
             refresh_news: bool = True) -> list[str]:
    try:
        news = gheymat_news.publish(write_doc, load_doc, now, env=env, http=http, log=log, archive_root=archive_root,
                                     refresh=refresh_news)
    except Exception as e:
        log(f"ai: news step failed, forecasts unaffected: {type(e).__name__}")
        try:
            kept = gheymat_news.reseal(write_doc, load_doc(gheymat_news.LOGICAL), now or datetime.now(UTC))
        except Exception:
            kept = None
        return kept["ids"] if kept else []
    if not news:
        return []
    if news["skipped"]:
        log(f"ai: news {len(news['ids'])} items re-sealed")
    else:
        log(f"ai: news {len(news['ids'])} items ({news['new']} new, {news['dropped']} dropped, "
            f"{news['in']} in / {news['out']} out tokens)")
    return news.get("top") or news["ids"]


SIGNALS_ENABLED = False


def shadow_signals(daily, signals_http, archive_root, now, log, env) -> None:
    flags = env if env is not None else os.environ
    if SIGNALS_ENABLED or signals_http is None or flags.get("GHEYMAT_SIGNAL_SHADOW") != "1":
        return
    try:
        ctx = signal_context(signals_http, archive_root, now, log)
        if ctx is not None:
            log(signal_shadow.line(signal_shadow.score(daily, ctx)))
    except Exception as e:
        log(f"ai: signal shadow skipped: {type(e).__name__}")


def run_step(daily: dict, write_doc, load_doc, now: datetime | None = None, log=print, env=None, http=None,
             signals_http=None, archive_root=None, refresh_news: bool = True, live_prices=None,
             crypto_codes=()) -> dict | None:
    try:
        import gheymat_clearing
        gheymat_clearing.publish(write_doc, now, log)
    except Exception as e:
        log(f"ai: clearing skipped: {type(e).__name__}")
    news_ids = run_news(write_doc, load_doc, now, log, env, http, archive_root, refresh_news)
    state_dir = (os.environ if env is None else env).get("GHEYMAT_STATE_DIR") or None
    try:
        import news_days
        news_days.update(write_doc, load_doc, state_dir, load_doc(gheymat_news.LOGICAL),
                         now or datetime.now(UTC), log, env=env)
    except Exception as e:
        log(f"ai: news archive skipped: {type(e).__name__}")
    try:
        import next_day
        next_day.publish(daily, write_doc, load_doc, now or datetime.now(UTC), log)
    except Exception as e:
        log(f"ai: next-day ranges skipped: {type(e).__name__}")
    signal_ctx = signal_context(signals_http, archive_root, now, log) if SIGNALS_ENABLED and signals_http is not None else None
    try:
        summary = publish(daily, write_doc, load_doc, now, news_ids=news_ids, signal_ctx=signal_ctx,
                          archive_root=state_dir, log=log, live_prices=live_prices, env=env, crypto_codes=crypto_codes)
    except Exception as e:
        log(f"ai: step failed, prices unaffected: {type(e).__name__}")
        return None
    shadow_signals(daily, signals_http, archive_root, now, log, env)
    log(f"ai: {len(summary['published'])} forecasts ({summary['rebuilt']} rebuilt, {summary['resealed']} re-sealed), "
        f"{len(summary['withheld'])} withheld")
    if summary["withheld"]:
        reasons = sorted(summary["withheld"].values())
        log("ai: withheld " + " ".join(f"{r}={reasons.count(r)}" for r in dict.fromkeys(reasons)))
    return summary
