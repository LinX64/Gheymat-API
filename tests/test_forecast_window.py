import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import gheymat_forecast as fc


def gapped_returns():
    rng = random.Random(7)
    closes, day, price = [], date(2020, 1, 1), 100.0
    for _ in range(900):
        closes.append((day, price))
        day += timedelta(days=rng.choice((1, 1, 1, 1, 1, 2, 3, 9)))
        price *= 1 + rng.uniform(-0.02, 0.02)
    return fc.Series(closes).horizon_returns()


def full_scan(returns, basis_date, sigma_now, method):
    earliest = basis_date - timedelta(days=fc.LOOKBACK_DAYS)
    window = [(r, s) for b, t, r, s in returns if t <= basis_date and b >= earliest]
    if len(window) < fc.MIN_RETURNS_FOR_BAND:
        return None
    filtered = method in fc.FILTERED_METHODS
    usable = sorted(r / s if filtered else r for r, s in window)
    scale = sigma_now if filtered else 1
    return tuple(fc.quantile(usable, q) * scale for q in (fc.Q_LOW, fc.Q_MID, fc.Q_HIGH))


@pytest.mark.parametrize("method", [sorted(fc.FILTERED_METHODS)[0], sorted(fc.EMPIRICAL_METHODS)[0]])
def test_band_window_matches_a_full_scan(method):
    returns = gapped_returns()
    first, last = returns[0][0], returns[-1][1]
    span = (last - first).days + 2 * fc.LOOKBACK_DAYS
    days = [first + timedelta(days=offset) for offset in range(-30, span)]
    bands = [fc.band_at(returns, day, 0.01, method) for day in days]
    assert bands == [full_scan(returns, day, 0.01, method) for day in days]
    assert any(band is None for band in bands) and any(band is not None for band in bands)
