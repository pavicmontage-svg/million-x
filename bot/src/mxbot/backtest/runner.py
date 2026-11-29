"""Builds streams for strategies A and C from stored data and runs backtests."""
from __future__ import annotations

import dataclasses
import math
from typing import Any, Iterable, Optional

import numpy as np

from ..config import Settings
from ..risk import GovernorConfig, PortfolioLimits, cost_model_for
from ..strategies import trend_a
from .data import Bars, load_bars, load_funding, ms
from .engine import Backtest, BacktestConfig, Stream
from .metrics import summarize

IS_START, IS_END = "2020-01-01", "2024-01-01"
OOS_START = "2024-01-01"


def a_stream(bars: Bars, p: "trend_a.AParams", settings: Settings, priority: int = 0) -> Stream:
    sig, f = trend_a.signals(bars.symbol, bars.h, bars.l, bars.c, bars.v, p)
    st = Stream("A", bars.symbol, bars.tf_ms, bars.open_time, bars.o, bars.h, bars.l, bars.c,
                bars.mo, bars.mh, bars.ml, bars.mc, signals=sig, priority=priority,
                cost=cost_model_for(bars.symbol, settings.costs, settings.execution.major_symbols))
    st.atr_trail["A"] = f.atr_trail
    if p.donchian_exit:
        st.donchian_exit["A"] = (f.exit_lo, f.exit_hi)
    st.meta = {"counts": f.counts}          # type: ignore[attr-defined]
    return st


def bt_config(settings: Settings, start: str, end: Optional[str], initial: float = 10_000.0) -> BacktestConfig:
    r = settings.risk
    return BacktestConfig(
        initial_capital=initial, capital_cap=math.inf,
        limits=PortfolioLimits(correlated_same_direction_pct=r.correlated_same_direction_risk_pct,
                               total_open_risk_pct=r.total_open_risk_pct,
                               max_effective_leverage=r.max_effective_leverage,
                               fat_finger_max_notional_pct=r.fat_finger_max_notional_pct,
                               min_free_margin_pct=r.min_free_margin_pct),
        governor=GovernorConfig.from_settings(settings), liquidation_multiple=r.liquidation_distance_multiple,
        start_ms=ms(start), end_ms=ms(end) if end else 2 ** 62,
        funding_entry_max_apr=settings.execution.funding_entry_max_apr_pct)


def run_a(settings: Settings, data_dir: str, start: str, end: Optional[str], *, overrides: Optional[dict] = None,
          symbols: Optional[Iterable[str]] = None, bars_cache: Optional[dict] = None) -> Backtest:
    p = dataclasses.replace(trend_a.AParams.from_settings(settings), **(overrides or {}))
    syms = list(symbols or settings.strategy_a.symbols)
    streams, funding = [], {}
    for k, s in enumerate(syms):
        b = (bars_cache or {}).get((s, "4h")) or load_bars(data_dir, s, "4h")
        if bars_cache is not None:
            bars_cache[(s, "4h")] = b
        if end:
            b = b.slice_until(ms(end) + 30 * 86_400_000)    # let open trades finish a little after the period
        streams.append(a_stream(b, p, settings, priority=k))
        funding[s] = load_funding(data_dir, s)
    cfg = bt_config(settings, start, end)
    return Backtest(streams, funding, cfg).run()


def filter_table(bt: Backtest, streams_counts: Optional[list[dict]] = None) -> dict[str, Any]:
    out: dict[str, Any] = {k: dict(v) for k, v in bt.filters.items()}
    if streams_counts:
        agg: dict[str, int] = {}
        for c in streams_counts:
            for k, v in c.items():
                agg[k] = agg.get(k, 0) + v
        out["signal_stage"] = agg
    return out


def stats(bt: Backtest, strategy: Optional[str] = None) -> dict[str, Any]:
    """Metrics over the test period only (the warm-up before start_ms is flat and excluded)."""
    eq = [e for e in bt.equity if e[0] >= bt.cfg.start_ms]
    return summarize(bt.trades, eq, bt.cfg.initial_capital, strategy=strategy)


# ---- strategy C -----------------------------------------------------------------------

def c_stream(settings: Settings, data_dir: str, symbol: str, p, cache: dict, priority: int = 10) -> Stream:
    from ..regime import classify
    from ..strategies import vwap_c
    b15 = cache.get((symbol, "15m")) or load_bars(data_dir, symbol, "15m")
    b1 = cache.get((symbol, "1m")) or load_bars(data_dir, symbol, "1m")
    b4 = cache.get((symbol, "4h")) or load_bars(data_dir, symbol, "4h")
    cache[(symbol, "15m")], cache[(symbol, "1m")], cache[(symbol, "4h")] = b15, b1, b4
    r = settings.regime
    reg4 = classify(b4.h, b4.l, b4.c, adx_period=r.adx_period, trend_adx_min=r.trend_adx_min,
                    range_adx_max=r.range_adx_max, ema_fast=r.ema_fast, ema_slow=r.ema_slow)
    f = vwap_c.features(b15.open_time, b15.h, b15.l, b15.c, b15.v, b1.open_time, b1.h, b1.l, b1.c, b1.v,
                        reg4, b4.close_time, p)
    sig = vwap_c.signals(symbol, b15.open_time, b15.o, b15.h, b15.l, b15.c, b15.v, f, p)
    st = Stream("C", symbol, b15.tf_ms, b15.open_time, b15.o, b15.h, b15.l, b15.c, b15.mo, b15.mh, b15.ml, b15.mc,
                signals=sig, priority=priority,
                cost=cost_model_for(symbol, settings.costs, settings.execution.major_symbols))
    st.atr_trail["C1"] = f.atr
    st.signal_exit["C1"] = vwap_c.c1_signal_exit(f, b15.c, p.c1_exit_closes_below_vwap)
    st.dynamic_target_fn["C2"] = vwap_c.c2_target_fn(f, p.c2_half_exit)
    st.intrabar_override = vwap_c.force_close_override(b15.open_time, b1.open_time, b1.h, b1.l, b1.o, b1.mh, b1.ml, p)
    st.meta = {"counts": f.counts, "features": f}          # type: ignore[attr-defined]
    return st


def run_c(settings: Settings, data_dir: str, start: str, end: Optional[str], *, overrides: Optional[dict] = None,
          symbols: Optional[Iterable[str]] = None, cache: Optional[dict] = None,
          only: Optional[str] = None) -> tuple[Backtest, list[dict]]:
    from ..strategies import vwap_c
    p = dataclasses.replace(vwap_c.CParams.from_settings(settings), **(overrides or {}))
    if only == "C1":
        p = dataclasses.replace(p, c2_enabled=False)
    elif only == "C2":
        p = dataclasses.replace(p, c1_enabled=False)
    cache = {} if cache is None else cache
    streams, funding, counts = [], {}, []
    for k, s in enumerate(symbols or settings.strategy_c.symbols):
        st = c_stream(settings, data_dir, s, p, cache, priority=10 + k)
        counts.append(st.meta["counts"])            # type: ignore[attr-defined]
        streams.append(st)
        funding[s] = load_funding(data_dir, s)
    return Backtest(streams, funding, bt_config(settings, start, end)).run(), counts


def run_portfolio(settings: Settings, data_dir: str, start: str, end: Optional[str], *, include_c: bool,
                  cache: Optional[dict] = None) -> Backtest:
    """A and (optionally) C together with all portfolio limits; A has priority on a symbol."""
    from ..strategies import vwap_c
    cache = {} if cache is None else cache
    pa = trend_a.AParams.from_settings(settings)
    streams, funding = [], {}
    for k, s in enumerate(settings.strategy_a.symbols):
        b = cache.get((s, "4h")) or load_bars(data_dir, s, "4h")
        cache[(s, "4h")] = b
        streams.append(a_stream(b, pa, settings, priority=k))
        funding[s] = load_funding(data_dir, s)
    if include_c:
        pc = vwap_c.CParams.from_settings(settings)
        for k, s in enumerate(settings.strategy_c.symbols):
            streams.append(c_stream(settings, data_dir, s, pc, cache, priority=10 + k))
            funding[s] = load_funding(data_dir, s)
    return Backtest(streams, funding, bt_config(settings, start, end)).run()
