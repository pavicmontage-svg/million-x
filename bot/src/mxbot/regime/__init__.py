"""Market regime per symbol on 4h (spec 8.1)."""
from __future__ import annotations

import numpy as np

from ..indicators import adx, ema

TREND_UP, TREND_DOWN, RANGE, NEUTRAL = 1, -1, 2, 0
NAMES = {TREND_UP: "TREND_UP", TREND_DOWN: "TREND_DOWN", RANGE: "RANGE", NEUTRAL: "NEUTRAL"}


def classify(high, low, close, *, adx_period: int = 14, trend_adx_min: float = 25.0, range_adx_max: float = 20.0,
             ema_fast: int = 50, ema_slow: int = 200, use_adx: bool = True) -> np.ndarray:
    """Regime code per bar (value at i uses data up to and including bar i).

    TREND up: ADX > 25, EMA50 > EMA200 and close > EMA200 (down: symmetric).
    RANGE: ADX < 20. NEUTRAL: everything else, and warm-up bars.
    `use_adx=False` is the strategy-A variant "regime without the ADX condition":
    trend is then defined by the EMA conditions alone (RANGE is not used by A).
    """
    c = np.asarray(close, dtype="float64")
    a = adx(high, low, close, adx_period)
    ef, es = ema(c, ema_fast), ema(c, ema_slow)
    out = np.full(len(c), NEUTRAL, dtype="int8")
    ready = ~np.isnan(es) & (~np.isnan(a) if use_adx else True)
    trend_ok = (a > trend_adx_min) if use_adx else np.ones(len(c), dtype=bool)
    up = ready & trend_ok & (ef > es) & (c > es)
    dn = ready & trend_ok & (ef < es) & (c < es)
    out[up] = TREND_UP
    out[dn] = TREND_DOWN
    if use_adx:
        rng = ready & (a < range_adx_max) & ~up & ~dn
        out[rng] = RANGE
    return out
