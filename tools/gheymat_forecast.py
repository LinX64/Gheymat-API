from __future__ import annotations

import math
from bisect import bisect_left, bisect_right, insort
from datetime import date, timedelta
from operator import itemgetter
from statistics import median

METHODS = {"fhs": "filtered-quantile-v1", "eq": "empirical-quantile-v1", "fhs2": "filtered-quantile-v2",
           "regime": "regime-quantile-v1", "mix": "blended-quantile-v1", "mix2": "blended-quantile-v2"}
DEFAULT_METHOD = "fhs"
EWMA_LAMBDA = 0.94
EWMA_SEED_RETURNS = 30
BLEND_WEIGHT = 0.5
BLEND_LONG_RETURNS = 250
BLEND_METHODS = frozenset({"fhs2"})
FILTERED_METHODS = frozenset({"fhs", "fhs2"})
EMPIRICAL_METHODS = frozenset({"eq"})
REGIME_METHODS = frozenset({"regime"})
MIXES = {"mix": ("fhs", "regime"), "mix2": ("fhs2", "regime")}
COMPOSED_METHODS = REGIME_METHODS | frozenset(MIXES)
CHALLENGER = "mix"
WATCHED = ("fhs2", "regime", "mix2")
CHALLENGER_SINCE = date(2026, 12, 5)
REGIME_MIN_RETURNS = 100
TERCILE_LOW = 1 / 3
TERCILE_HIGH = 2 / 3
MIN_SIGMA = 1e-5
HORIZON_DAYS = 7
BAND = 0.8
Q_LOW, Q_MID, Q_HIGH = 0.1, 0.5, 0.9
TARGET_SLACK_DAYS = 3
LOOKBACK_DAYS = 3 * 365
MIN_RETURNS_FOR_BAND = 260
MIN_BACKTEST_WEEKS = 104
RECENT_WEEKS = 52
RECENT_WINDOW_DAYS = 90
MAX_RECENT_GAP_DAYS = 7
COVERAGE_ALL = (0.75, 0.85)
COVERAGE_RECENT = (0.70, 0.90)
UNUSUAL_PERCENTILE = 0.99
FRIDAY = 4
MAX_BASIS_TRADING_DAYS = 2
COINS = ("emami", "azadi", "half", "quarter", "gerami")
COIN_FORECASTS_ENABLED = False
COIN_SEALING_ENABLED = False


def clean_series(points):
    seen = {}
    for p in points:
        price = p.get("price")
        if price is None or not math.isfinite(price) or price <= 0:
            continue
        seen[date.fromisoformat(p["date"])] = float(price)
    return sorted(seen.items())


def quantile(sorted_values, q):
    if not sorted_values:
        raise ValueError("empty")
    pos = (len(sorted_values) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def regime_bin(pct):
    if pct < TERCILE_LOW:
        return "low"
    if pct >= TERCILE_HIGH:
        return "high"
    return "mid"


def _check_method(method):
    if method is not None and (method not in METHODS or method in MIXES):
        raise ValueError(method)


class Series:
    def __init__(self, closes):
        self.dates = [d for d, _ in closes]
        self.prices = [p for _, p in closes]
        self.sigma = ewma_sigma(self.prices)
        self._blend = None
        self._returns = {}
        self._regimes = None
        self._regime_by_date = None
        self._bands = {}

    def sigma_for(self, method=None):
        _check_method(method)
        if method in BLEND_METHODS:
            if self._blend is None:
                self._blend = blended_sigma(self.prices, self.sigma)
            return self._blend
        return self.sigma

    def sigma_at(self, day, method=None):
        i = bisect_right(self.dates, day) - 1
        return self.sigma_for(method)[i] if i >= 0 else None

    def close_on_or_before(self, day, earliest):
        i = bisect_right(self.dates, day) - 1
        if i < 0 or self.dates[i] < earliest:
            return None
        return self.dates[i], self.prices[i]

    def returns_for(self, method=None):
        _check_method(method)
        key = method in BLEND_METHODS
        if key not in self._returns:
            self._returns[key] = self.horizon_returns(method)
        return self._returns[key]

    def regimes(self):
        if self._regimes is None:
            window, out, lo, hi = [], [], 0, 0
            for i, d in enumerate(self.dates):
                while hi < i:
                    insort(window, self.sigma[hi])
                    hi += 1
                new_lo = bisect_left(self.dates, d - timedelta(days=LOOKBACK_DAYS))
                while lo < new_lo:
                    del window[bisect_left(window, self.sigma[lo])]
                    lo += 1
                if i - lo < MIN_RETURNS_FOR_BAND:
                    out.append(None)
                    continue
                now = self.sigma[i]
                less = bisect_left(window, now)
                equal = bisect_right(window, now) - less
                out.append(regime_bin((less + 0.5 * equal) / len(window)))
            self._regimes = out
        return self._regimes

    def regime_of(self, day):
        if self._regime_by_date is None:
            self._regime_by_date = dict(zip(self.dates, self.regimes()))
        if day in self._regime_by_date:
            return self._regime_by_date[day]
        i = bisect_right(self.dates, day) - 1
        return self.regimes()[i] if i >= 0 else None

    def horizon_returns(self, method=None):
        out = []
        for d, p, s in zip(self.dates, self.prices, self.sigma_for(method)):
            target = d + timedelta(days=HORIZON_DAYS)
            hit = self.close_on_or_before(target, target - timedelta(days=TARGET_SLACK_DAYS))
            if hit is not None and hit[0] > d:
                out.append((d, hit[0], math.log(hit[1] / p), s))
        return out


def ewma_sigma(prices):
    if not prices:
        return []
    rets = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    seed = rets[:EWMA_SEED_RETURNS]
    var = sum(r * r for r in seed) / len(seed) if seed else MIN_SIGMA ** 2
    out = [max(math.sqrt(var), MIN_SIGMA)]
    for r in rets:
        var = EWMA_LAMBDA * var + (1 - EWMA_LAMBDA) * r * r
        out.append(max(math.sqrt(var), MIN_SIGMA))
    return out


def blended_sigma(prices, ewma=None, weight=BLEND_WEIGHT, long_returns=BLEND_LONG_RETURNS):
    ewma = ewma_sigma(prices) if ewma is None else ewma
    rets = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    cum = [0.0]
    for r in rets:
        cum.append(cum[-1] + r * r)
    out = []
    for i, e in enumerate(ewma):
        end = i - 1
        lo = max(0, end - long_returns)
        n = end - lo
        if n <= 0:
            out.append(e)
            continue
        long_var = (cum[end] - cum[lo]) / n
        out.append(max(math.sqrt((1 - weight) * e * e + weight * long_var), MIN_SIGMA))
    return out


def band_at(returns, basis_date, sigma_now=None, method=DEFAULT_METHOD):
    if method not in FILTERED_METHODS and method not in EMPIRICAL_METHODS:
        raise ValueError(method)
    earliest = basis_date - timedelta(days=LOOKBACK_DAYS)
    start = bisect_left(returns, earliest, key=itemgetter(0))
    end = bisect_right(returns, basis_date, key=itemgetter(0))
    window = [(r, s) for _, t, r, s in returns[start:end] if t <= basis_date]
    if len(window) < MIN_RETURNS_FOR_BAND:
        return None
    if method in FILTERED_METHODS:
        if sigma_now is None:
            return None
        usable = sorted(r / s for r, s in window)
        return tuple(quantile(usable, q) * sigma_now for q in (Q_LOW, Q_MID, Q_HIGH))
    usable = sorted(r for r, _ in window)
    return quantile(usable, Q_LOW), quantile(usable, Q_MID), quantile(usable, Q_HIGH)


def regime_band(series, returns, basis_date, sigma_now):
    earliest = basis_date - timedelta(days=LOOKBACK_DAYS)
    window = [(b, r / s) for b, t, r, s in returns if t <= basis_date and b >= earliest]
    if len(window) < MIN_RETURNS_FOR_BAND or sigma_now is None:
        return None
    state = series.regime_of(basis_date)
    same = [v for b, v in window if state is not None and series.regime_of(b) == state]
    usable = sorted(same if len(same) >= REGIME_MIN_RETURNS else [v for _, v in window])
    return tuple(quantile(usable, q) * sigma_now for q in (Q_LOW, Q_MID, Q_HIGH))


def method_band(series, basis_date, method):
    if method not in METHODS:
        raise ValueError(method)
    key = (method, basis_date)
    if key not in series._bands:
        if method in MIXES:
            bands = [method_band(series, basis_date, m) for m in MIXES[method]]
            band = None if any(b is None for b in bands) else tuple(sum(v) / len(v) for v in zip(*bands))
        elif method in REGIME_METHODS:
            band = regime_band(series, series.returns_for(method), basis_date, series.sigma_at(basis_date, method))
        else:
            band = band_at(series.returns_for(method), basis_date, series.sigma_at(basis_date, method), method)
        series._bands[key] = band
    return series._bands[key]


def interval_score(lo, hi, actual, alpha=1 - BAND):
    score = hi - lo
    if actual < lo:
        score += 2 / alpha * (lo - actual)
    elif actual > hi:
        score += 2 / alpha * (actual - hi)
    return score


def pinball(q, pred, actual):
    diff = actual - pred
    return q * diff if diff >= 0 else (q - 1) * diff


def summarize(weeks):
    if not weeks:
        return {"coverage": 0.0, "meanIntervalScore": None, "medianErr": None, "medianNaiveErr": None, "n": 0}
    n = len(weeks)
    return {
        "coverage": coverage(weeks),
        "meanIntervalScore": sum(w["intervalScore"] for w in weeks) / n,
        "medianErr": median(w["err"] for w in weeks),
        "medianNaiveErr": median(w["naiveErr"] for w in weeks),
        "n": n,
    }


def backtest(series, returns, method=DEFAULT_METHOD, band_fn=None):
    if method not in METHODS:
        raise ValueError(method)
    composed = method in COMPOSED_METHODS
    if composed and band_fn is not None:
        raise ValueError(method)
    if method in BLEND_METHODS:
        returns = series.horizon_returns(method)
    weeks = []
    if not series.dates:
        return weeks
    cursor = series.dates[-1] - timedelta(days=HORIZON_DAYS)
    first = series.dates[0]
    while cursor > first:
        basis = series.close_on_or_before(cursor, cursor - timedelta(days=TARGET_SLACK_DAYS))
        if basis is not None:
            bdate, bprice = basis
            target = bdate + timedelta(days=HORIZON_DAYS)
            actual = series.close_on_or_before(target, target - timedelta(days=TARGET_SLACK_DAYS))
            if composed:
                band = method_band(series, bdate, method)
            elif band_fn is None:
                sigma_now = series.sigma_at(bdate, method)
                band = band_at(returns, bdate, sigma_now, method)
            else:
                band = band_fn(bdate, series.sigma_at(bdate, method))
            if actual is not None and band is not None:
                lo, mid, hi = (bprice * math.exp(x) for x in band)
                weeks.append({
                    "basisDate": bdate, "basis": bprice, "actual": actual[1],
                    "low": lo, "likely": mid, "high": hi,
                    "inside": lo <= actual[1] <= hi,
                    "err": abs(mid - actual[1]) / actual[1],
                    "naiveErr": abs(bprice - actual[1]) / actual[1],
                    "intervalScore": interval_score(lo, hi, actual[1]) / bprice,
                    "pinball": (pinball(Q_LOW, lo, actual[1]) + pinball(Q_MID, mid, actual[1])
                                + pinball(Q_HIGH, hi, actual[1])) / 3 / bprice,
                })
        cursor -= timedelta(days=HORIZON_DAYS)
    weeks.reverse()
    return weeks


def previous_trading_day(today):
    d = today - timedelta(days=1)
    while d.weekday() == FRIDAY:
        d -= timedelta(days=1)
    return d


def basis_is_fresh(basis_date, today):
    floor = today
    for _ in range(MAX_BASIS_TRADING_DAYS):
        floor = previous_trading_day(floor)
    return basis_date >= floor


def max_recent_gap(series, today):
    window_start = today - timedelta(days=RECENT_WINDOW_DAYS)
    recent = [d for d in series.dates if d >= window_start]
    if not recent:
        return None
    gaps = [(b - a).days for a, b in zip(recent, recent[1:])]
    gaps.append((today - recent[-1]).days)
    return max(gaps)


def coverage(weeks):
    return sum(1 for w in weeks if w["inside"]) / len(weeks) if weeks else 0.0


def beats_no_change(weeks):
    return bool(weeks) and all(
        median(w["err"] for w in part) < median(w["naiveErr"] for w in part)
        for part in (weeks, weeks[-RECENT_WEEKS:])
    )


def apply_skill(likely, basis_price, mape, naive_mape, skilled):
    return (likely, mape) if skilled else (basis_price, max(mape, naive_mape))


def price_digits(value):
    return round(value, 2) if value >= 1 else float(f"{value:.6g}")


def blended_forecast(code, series, returns, signal_ctx, weeks, basis, method, widest):
    basis_date, basis_price = basis
    try:
        import gheymat_blend
        pick = gheymat_blend.choose(code, series, returns, signal_ctx, weeks, basis_date, method)
    except Exception:
        return None
    if pick is None:
        return None
    low, likely, high = (basis_price * math.exp(x) for x in pick["band"])
    likely, mape = apply_skill(likely, basis_price, pick["mape"], pick["naive"], pick["skilled"])
    if not (0 < low <= likely <= high and high / low <= widest):
        return None
    return {"low": low, "likely": likely, "high": high, "mape": mape, "naive": pick["naive"],
            "method": gheymat_blend.method_name(method, pick["suffix"]), "signals": pick["signals"],
            "coverage": pick["coverage"], "weeks": pick["weeks"]}


def unusual_move(series, returns, basis_date, basis_price):
    past_abs = sorted(abs(r) for b, _, r, _ in returns if b < basis_date - timedelta(days=HORIZON_DAYS))
    latest = series.close_on_or_before(basis_date - timedelta(days=HORIZON_DAYS),
                                       basis_date - timedelta(days=HORIZON_DAYS + TARGET_SLACK_DAYS))
    if latest is not None and past_abs:
        return abs(math.log(basis_price / latest[1])) > quantile(past_abs, UNUSUAL_PERCENTILE)
    return False


def basis_problem(series, basis, today, history_close):
    basis_date, basis_price = basis
    if history_close is not None and (basis_date.isoformat(), basis_price) != (history_close["date"], history_close["price"]):
        return "basis-mismatch"
    if not basis_is_fresh(basis_date, today):
        return "basis-stale"
    gap = max_recent_gap(series, today)
    if gap is None or gap > MAX_RECENT_GAP_DAYS:
        return "recent-gap"
    return None


def backtest_problem(weeks):
    if len(weeks) < MIN_BACKTEST_WEEKS:
        return "history"
    if not COVERAGE_ALL[0] <= coverage(weeks) <= COVERAGE_ALL[1]:
        return "calibration"
    if not COVERAGE_RECENT[0] <= coverage(weeks[-RECENT_WEEKS:]) <= COVERAGE_RECENT[1]:
        return "calibration-recent"
    return None


def latest_band(series, returns, basis_date, method):
    if method in COMPOSED_METHODS:
        return method_band(series, basis_date, method)
    return band_at(returns, basis_date, series.sigma_at(basis_date, method), method)


def own_forecast(band, basis_price, weeks, method):
    low, likely, high = (basis_price * math.exp(x) for x in band)
    mape = median(w["err"] for w in weeks) * 100
    naive = median(w["naiveErr"] for w in weeks) * 100
    likely, mape = apply_skill(likely, basis_price, mape, naive, beats_no_change(weeks))
    return {"low": low, "likely": likely, "high": high, "mape": mape, "naive": naive, "method": METHODS[method],
            "signals": [], "coverage": coverage(weeks), "weeks": len(weeks)}


def forecast_document(code, generated_at, basis, found, unusual):
    basis_date, basis_price = basis
    return {
        "code": code,
        "generatedAt": generated_at,
        "basis": {"date": basis_date.isoformat(), "price": basis_price},
        "horizonDays": HORIZON_DAYS,
        "target": (basis_date + timedelta(days=HORIZON_DAYS)).isoformat(),
        "likely": price_digits(found["likely"]),
        "low": price_digits(found["low"]),
        "high": price_digits(found["high"]),
        "band": BAND,
        "coverage": round(found["coverage"], 3),
        "backtestWeeks": found["weeks"],
        "error": {"mape": round(found["mape"], 2), "naiveMape": round(found["naive"], 2)},
        "unusual": unusual,
        "method": found["method"],
        "track": [],
        "signals": found["signals"],
    }


def build_forecast(code, points, today, generated_at, history_close=None, method=DEFAULT_METHOD, signal_ctx=None):
    closes = clean_series(points)
    if not closes:
        return None, "no-history"
    series, basis = Series(closes), closes[-1]
    problem = basis_problem(series, basis, today, history_close)
    if problem:
        return None, problem
    composed = method in COMPOSED_METHODS
    returns = series.returns_for(None if composed else method)
    weeks = backtest(series, returns, method)
    problem = backtest_problem(weeks)
    if problem:
        return None, problem
    band = latest_band(series, returns, basis[0], method)
    if band is None:
        return None, "history"
    found = own_forecast(band, basis[1], weeks, method)
    all_r = [r for _, _, r, _ in returns]
    widest = math.exp(max(all_r) - min(all_r))
    if not (0 < found["low"] <= found["likely"] <= found["high"]) or found["high"] / found["low"] > widest:
        return None, "sanity"
    if signal_ctx is not None and method not in BLEND_METHODS and not composed:
        found = blended_forecast(code, series, returns, signal_ctx, weeks, basis, method, widest) or found
    return forecast_document(code, generated_at, basis, found, unusual_move(series, returns, *basis)), None


def coin_forecast(code, points, today, generated_at):
    recorded = [p for p in points if not p.get("backfill")]
    if not recorded:
        return None, "no-recorded-close"
    return build_forecast(code, points, today, generated_at,
                          history_close=max(recorded, key=lambda p: p["date"]))


def publish_coin_forecasts(points_by_code, write_doc, today, generated_at):
    published, withheld = [], {}
    if not COIN_FORECASTS_ENABLED:
        return published, withheld
    for code in COINS:
        doc, reason = coin_forecast(code, points_by_code.get(code, []), today, generated_at)
        if doc is None:
            withheld[code] = reason
            continue
        write_doc(f"v1/ai/forecast/{code}", doc)
        published.append(code)
    return published, withheld
