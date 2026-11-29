"""Strategy A - trend following on 4h (spec 8.2). Pure functions, no I/O.

Long (short symmetric) at the close of bar i when:
  1. regime TREND up (ADX(14) > 25, EMA50 > EMA200, close > EMA200)
  2. close > highest high of the previous 20 bars (Donchian 20, current bar excluded)
  3. volume >= 1.2 x average volume of the previous 20 bars
  4. ATR(14)/price not in the top 10 % of the previous 365 days (past values only)
Entry: market at the next open; stop entry - 2 x ATR(14). Exits per 7.2.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..backtest.engine import EntrySignal
from ..indicators import atr, rolling_max_prev, rolling_mean_prev, rolling_min_prev, rolling_percentile_rank_prev
from ..regime import TREND_DOWN, TREND_UP, classify
from .exits import ExitRules

BARS_PER_DAY_4H = 6


@dataclass(frozen=True)
class AParams:
    donchian: int = 20
    volume_lookback: int = 20
    volume_multiple: float = 1.2
    atr_period: int = 14
    atr_pct_lookback_bars: int = 365 * BARS_PER_DAY_4H
    atr_pct_max: float = 90.0
    initial_stop_atr: float = 2.0
    min_stop_atr: float = 1.5
    max_cost_fraction: float = 0.10
    risk_pct: float = 0.4
    breakeven_r: Optional[float] = 1.0
    partial_tp_r: float = 2.0
    partial_tp_fraction: float = 0.33
    chandelier_k: Optional[float] = 3.0
    chandelier_atr: int = 22
    time_stop_bars: Optional[int] = 20
    donchian_exit: Optional[int] = None          # variant: exit on close beyond Donchian(10) instead of Chandelier
    use_adx: bool = True
    adx_period: int = 14
    trend_adx_min: float = 25.0
    range_adx_max: float = 20.0
    ema_fast: int = 50
    ema_slow: int = 200
    leverage: float = 3.0
    stop_cross_buffer: float = 0.0005

    @classmethod
    def from_settings(cls, s) -> "AParams":
        a, r = s.strategy_a, s.regime
        return cls(donchian=a.donchian_period, volume_lookback=a.volume_lookback, volume_multiple=a.volume_multiple,
                   atr_period=a.atr_period, atr_pct_lookback_bars=a.atr_percentile_lookback_days * BARS_PER_DAY_4H,
                   atr_pct_max=a.atr_percentile_max, initial_stop_atr=a.initial_stop_atr, min_stop_atr=a.min_stop_atr,
                   max_cost_fraction=a.max_cost_fraction_of_r, risk_pct=a.risk_per_trade_pct,
                   breakeven_r=a.breakeven_r, partial_tp_r=a.partial_tp_r, partial_tp_fraction=a.partial_tp_fraction,
                   chandelier_k=a.chandelier_k, chandelier_atr=a.chandelier_atr_period,
                   time_stop_bars=a.time_stop.bars if a.time_stop else None, use_adx=a.use_adx_in_regime,
                   adx_period=r.adx_period, trend_adx_min=r.trend_adx_min, range_adx_max=r.range_adx_max,
                   ema_fast=r.ema_fast, ema_slow=r.ema_slow, leverage=a.leverage,
                   stop_cross_buffer=s.execution.stop_cross_buffer_bps / 10_000)

    def rules(self) -> ExitRules:
        return ExitRules(breakeven_r=self.breakeven_r, partial_tp_r=self.partial_tp_r,
                         partial_tp_fraction=self.partial_tp_fraction,
                         chandelier_k=None if self.donchian_exit else self.chandelier_k,
                         time_stop_bars=self.time_stop_bars, donchian_exit_n=self.donchian_exit,
                         stop_cross_buffer=self.stop_cross_buffer)


# The variants of spec 10, one at a time against the base. Nothing else.
A_VARIANTS: dict[str, dict] = {
    "stop_1.5atr": {"initial_stop_atr": 1.5},
    "stop_2.5atr": {"initial_stop_atr": 2.5},
    "stop_3atr": {"initial_stop_atr": 3.0},
    "exit_donchian10": {"donchian_exit": 10},
    "breakeven_1.5r": {"breakeven_r": 1.5},
    "no_breakeven": {"breakeven_r": None},
    "no_time_stop": {"time_stop_bars": None},
    "regime_no_adx": {"use_adx": False},
}


@dataclass
class AFeatures:
    atr: np.ndarray
    atr_trail: np.ndarray
    don_hi: np.ndarray
    don_lo: np.ndarray
    vol_avg: np.ndarray
    atr_rank: np.ndarray
    regime: np.ndarray
    exit_lo: Optional[np.ndarray] = None
    exit_hi: Optional[np.ndarray] = None
    counts: dict[str, int] = field(default_factory=dict)


def features(h, l, c, v, p: AParams) -> AFeatures:
    a = atr(h, l, c, p.atr_period)
    with np.errstate(invalid="ignore", divide="ignore"):
        rank = rolling_percentile_rank_prev(a / np.asarray(c, dtype=float), p.atr_pct_lookback_bars)
    f = AFeatures(atr=a, atr_trail=atr(h, l, c, p.chandelier_atr), don_hi=rolling_max_prev(h, p.donchian),
                  don_lo=rolling_min_prev(l, p.donchian), vol_avg=rolling_mean_prev(v, p.volume_lookback),
                  atr_rank=rank,
                  regime=classify(h, l, c, adx_period=p.adx_period, trend_adx_min=p.trend_adx_min,
                                  range_adx_max=p.range_adx_max, ema_fast=p.ema_fast, ema_slow=p.ema_slow,
                                  use_adx=p.use_adx))
    if p.donchian_exit:
        f.exit_lo, f.exit_hi = rolling_min_prev(l, p.donchian_exit), rolling_max_prev(h, p.donchian_exit)
    return f


def signals(symbol: str, h, l, c, v, p: AParams) -> tuple[dict[int, list[EntrySignal]], AFeatures]:
    """Signals at bar closes; also counts how many breakouts each filter removed."""
    f = features(h, l, c, v, p)
    c = np.asarray(c, dtype=float)
    v = np.asarray(v, dtype=float)
    warm = ~np.isnan(f.atr_rank) & ~np.isnan(f.don_hi) & ~np.isnan(f.vol_avg) & ~np.isnan(f.atr)
    brk_up = warm & (c > f.don_hi)
    brk_dn = warm & (c < f.don_lo)
    counts = {"breakouts": int(brk_up.sum() + brk_dn.sum())}
    up = brk_up & (f.regime == TREND_UP)
    dn = brk_dn & (f.regime == TREND_DOWN)
    counts["removed_regime"] = counts["breakouts"] - int(up.sum() + dn.sum())
    vol_ok = v >= p.volume_multiple * f.vol_avg
    counts["removed_volume"] = int((up & ~vol_ok).sum() + (dn & ~vol_ok).sum())
    up, dn = up & vol_ok, dn & vol_ok
    atr_ok = f.atr_rank * 100 <= p.atr_pct_max
    counts["removed_atr_percentile"] = int((up & ~atr_ok).sum() + (dn & ~atr_ok).sum())
    up, dn = up & atr_ok, dn & atr_ok
    counts["signals"] = int(up.sum() + dn.sum())
    f.counts = counts
    out: dict[int, list[EntrySignal]] = {}
    rules = p.rules()
    for side, mask in ((1, up), (-1, dn)):
        for i in np.nonzero(mask)[0]:
            out.setdefault(int(i), []).append(EntrySignal(
                strategy="A", symbol=symbol, side=side, index=int(i), ref_price=float(c[i]), atr=float(f.atr[i]),
                risk_pct=p.risk_pct, rules=rules, max_cost_fraction=p.max_cost_fraction,
                min_stop_atr=p.min_stop_atr, stop_atr_mult=p.initial_stop_atr, target_r=p.partial_tp_r,
                leverage=p.leverage))
    return out, f


def latest_signal(symbol: str, h, l, c, v, p: AParams) -> Optional[EntrySignal]:
    """Live use: the signal (if any) at the last CLOSED bar of the given history."""
    sig, _ = signals(symbol, h, l, c, v, p)
    return (sig.get(len(c) - 1) or [None])[0]
