"""Indicators as pure numpy functions (spec 4). Every output at index i uses only
inputs at indices <= i (no lookahead); warm-up values are NaN.

Wilder smoothing is used for ATR and ADX (the classic definitions).
"""
from __future__ import annotations

import numpy as np

NAN = np.nan


def _f(x) -> np.ndarray:
    return np.asarray(x, dtype="float64")


def ema(x, period: int) -> np.ndarray:
    """EMA with alpha = 2/(n+1), seeded with the SMA of the first n values."""
    x = _f(x)
    out = np.full(len(x), NAN)
    if len(x) < period:
        return out
    a = 2.0 / (period + 1)
    out[period - 1] = x[:period].mean()
    for i in range(period, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def wilder(x, period: int) -> np.ndarray:
    """Wilder's RMA seeded with the SMA of the first `period` valid values."""
    x = _f(x)
    out = np.full(len(x), NAN)
    valid = np.nonzero(~np.isnan(x))[0]
    if len(valid) < period:
        return out
    start = valid[0]
    seed = start + period - 1
    out[seed] = x[start:seed + 1].mean()
    for i in range(seed + 1, len(x)):
        out[i] = (out[i - 1] * (period - 1) + x[i]) / period
    return out


def true_range(high, low, close) -> np.ndarray:
    h, l, c = _f(high), _f(low), _f(close)
    prev = np.concatenate([[NAN], c[:-1]])
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev), np.abs(l - prev)))
    tr[0] = h[0] - l[0]
    return tr


def atr(high, low, close, period: int = 14) -> np.ndarray:
    return wilder(true_range(high, low, close), period)


def adx(high, low, close, period: int = 14) -> np.ndarray:
    h, l, c = _f(high), _f(low), _f(close)
    up = np.concatenate([[NAN], h[1:] - h[:-1]])
    dn = np.concatenate([[NAN], l[:-1] - l[1:]])
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    plus_dm[0] = minus_dm[0] = NAN
    tr = true_range(h, l, c)
    tr[0] = NAN
    atr_ = wilder(tr, period)
    pdi = 100 * wilder(plus_dm, period) / atr_
    mdi = 100 * wilder(minus_dm, period) / atr_
    with np.errstate(invalid="ignore", divide="ignore"):
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    return wilder(dx, period)


def rolling_max_prev(x, n: int) -> np.ndarray:
    """max(x[i-n:i]) - the previous n values, EXCLUDING the current one (Donchian channel)."""
    x = _f(x)
    out = np.full(len(x), NAN)
    if len(x) <= n:
        return out
    from numpy.lib.stride_tricks import sliding_window_view
    w = sliding_window_view(x, n).max(axis=1)      # w[k] = max(x[k:k+n])
    out[n:] = w[:len(x) - n]
    return out


def rolling_min_prev(x, n: int) -> np.ndarray:
    return -rolling_max_prev(-_f(x), n)


def rolling_mean_prev(x, n: int) -> np.ndarray:
    """mean(x[i-n:i]) - previous n values, excluding the current one (spec 7: volume average)."""
    x = _f(x)
    out = np.full(len(x), NAN)
    if len(x) <= n:
        return out
    cs = np.concatenate([[0.0], np.cumsum(x)])
    out[n:] = (cs[n:len(x)] - cs[:len(x) - n]) / n
    return out


def rolling_percentile_rank_prev(x, n: int) -> np.ndarray:
    """Fraction (0..1) of the previous n values that are <= x[i]. Past values only.
    NaN until n previous values exist."""
    x = _f(x)
    out = np.full(len(x), NAN)
    for i in range(n, len(x)):
        w = x[i - n:i]
        if np.isnan(x[i]) or np.isnan(w).any():
            continue
        out[i] = np.count_nonzero(w <= x[i]) / n
    return out


def highest_since(high, start: int, end: int) -> float:
    return float(np.max(_f(high)[start:end + 1]))


def lowest_since(low, start: int, end: int) -> float:
    return float(np.min(_f(low)[start:end + 1]))


# ---- VWAP --------------------------------------------------------------------------

def anchored_vwap(high, low, close, volume, anchor_id) -> tuple[np.ndarray, np.ndarray]:
    """VWAP and volume-weighted sigma of the typical price, reset whenever `anchor_id`
    changes (day number for daily VWAP, week number for weekly). Value at i includes bar i.
    sigma = sqrt(sum(v*tp^2)/sum(v) - vwap^2)."""
    tp = (_f(high) + _f(low) + _f(close)) / 3.0
    v = _f(volume)
    a = np.asarray(anchor_id)
    vwap = np.full(len(tp), NAN)
    sig = np.full(len(tp), NAN)
    if len(tp) == 0:
        return vwap, sig
    starts = np.concatenate([[True], a[1:] != a[:-1]])
    grp = np.cumsum(starts) - 1
    pv, p2v = tp * v, tp * tp * v
    cs_v, cs_pv, cs_p2v = np.cumsum(v), np.cumsum(pv), np.cumsum(p2v)
    first = np.nonzero(starts)[0]
    base_v = np.concatenate([[0.0], cs_v])[first][grp]
    base_pv = np.concatenate([[0.0], cs_pv])[first][grp]
    base_p2v = np.concatenate([[0.0], cs_p2v])[first][grp]
    sv, spv, sp2v = cs_v - base_v, cs_pv - base_pv, cs_p2v - base_p2v
    with np.errstate(invalid="ignore", divide="ignore"):
        vwap = np.where(sv > 0, spv / sv, NAN)
        var = np.where(sv > 0, sp2v / sv - vwap * vwap, NAN)
    sig = np.sqrt(np.clip(var, 0, None))
    return vwap, sig
