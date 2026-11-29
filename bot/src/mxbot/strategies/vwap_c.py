"""Strategy C - VWAP on 15m (spec 8.3): C1 pullback in trend, C2 mean reversion in range.

Daily VWAP (reset 00:00 UTC) and its volume-weighted sigma bands are computed from 1m
perpetual bars; the value at a 15m close uses only 1m bars up to that close. The weekly
anchored VWAP starts Monday 00:00 UTC. The 4h regime is joined by CLOSE time (a 15m
signal only sees 4h bars that have closed). Signals are skipped when 1m data since the
anchor is incomplete.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np

from ..backtest.engine import EntrySignal
from ..indicators import anchored_vwap, atr, rolling_mean_prev
from ..regime import RANGE, TREND_DOWN, TREND_UP
from .exits import ExitRules, ManagedPosition

M1 = 60_000
M15 = 15 * M1
DAY = 86_400_000


@dataclass(frozen=True)
class CParams:
    risk_pct: float = 0.2
    leverage: float = 3.0
    atr_period: int = 14
    min_stop_atr: float = 1.0
    stop_atr_buffer: float = 0.3
    max_cost_fraction: float = 0.20
    volume_lookback: int = 20
    no_entry_first_minutes: int = 60
    no_entry_after_minute: int = 22 * 60
    force_close_minute: int = 23 * 60 + 55
    stop_cross_buffer: float = 0.0005
    # C1
    c1_enabled: bool = True
    c1_min_rr: float = 1.5
    c1_setup_max_bars: int = 8
    c1_tp_r: float = 2.0
    c1_tp_fraction: float = 0.5
    c1_chandelier_k: float = 2.0
    c1_breakeven_r: Optional[float] = 1.0
    c1_time_stop: Optional[int] = 16
    c1_exit_closes_below_vwap: int = 2
    c1_limit_entry: bool = False           # variant: post-only limit at daily VWAP, no confirmation, valid 2 bars
    # C2
    c2_enabled: bool = True
    c2_min_rr: float = 1.2
    c2_band: float = 2.0
    c2_trend_day_max: int = 6
    c2_breakeven_r: Optional[float] = 1.0
    c2_time_stop: Optional[int] = 8
    c2_limit_entry: bool = False           # variant: post-only limit at +2 sigma, stop at +3 sigma
    c2_half_exit: bool = False             # variant: 50 % at half way to VWAP
    neutral_c2_half_risk: bool = False

    @classmethod
    def from_settings(cls, s) -> "CParams":
        c = s.strategy_c
        return cls(risk_pct=c.risk_per_trade_pct, leverage=c.leverage, atr_period=c.atr_period,
                   min_stop_atr=c.min_stop_atr, stop_atr_buffer=c.stop_atr_buffer,
                   max_cost_fraction=c.max_cost_fraction_of_r, volume_lookback=c.volume_lookback,
                   no_entry_first_minutes=c.no_entry_first_minutes,
                   no_entry_after_minute=c.no_entry_after_utc.hour * 60 + c.no_entry_after_utc.minute,
                   force_close_minute=c.force_close_utc.hour * 60 + c.force_close_utc.minute,
                   stop_cross_buffer=s.execution.stop_cross_buffer_bps / 10_000,
                   c1_min_rr=c.c1.min_rr, c1_setup_max_bars=c.c1.setup_max_bars, c1_tp_r=c.c1.tp_r,
                   c1_tp_fraction=c.c1.tp_fraction, c1_chandelier_k=c.c1.chandelier_k,
                   c1_breakeven_r=c.c1.breakeven_r, c1_time_stop=c.c1.time_stop.bars if c.c1.time_stop else None,
                   c1_exit_closes_below_vwap=c.c1.exit_closes_below_vwap, c2_min_rr=c.c2.min_rr,
                   c2_band=c.c2.band_sigma, c2_trend_day_max=c.c2.trend_day_max_consecutive,
                   c2_breakeven_r=c.c2.breakeven_r, c2_time_stop=c.c2.time_stop.bars if c.c2.time_stop else None,
                   neutral_c2_half_risk=s.regime.neutral_allows_c2_half_risk)


C1_VARIANTS = {
    "c1_limit_at_vwap": {"c1_limit_entry": True},
    "c1_breakeven_1.5r": {"c1_breakeven_r": 1.5},
    "c1_no_breakeven": {"c1_breakeven_r": None},
}
C2_VARIANTS = {
    "c2_limit_at_2sigma": {"c2_limit_entry": True},
    "c2_half_exit": {"c2_half_exit": True},
    "c2_no_breakeven": {"c2_breakeven_r": None},
}


@dataclass
class CFeatures:
    vwap: np.ndarray
    sigma: np.ndarray
    wvwap: np.ndarray
    complete: np.ndarray
    atr: np.ndarray
    vol_avg: np.ndarray
    regime: np.ndarray
    minute_of_day: np.ndarray
    day: np.ndarray
    counts: dict[str, dict[str, int]] = field(default_factory=dict)


def vwap_at_15m_closes(t1, h1, l1, c1, v1, t15) -> tuple[np.ndarray, ...]:
    """Daily VWAP/sigma, weekly VWAP and data completeness at each 15m close."""
    t1 = np.asarray(t1, dtype="int64")
    day1 = t1 // DAY
    week1 = (day1 + 3) // 7                        # weeks start on Monday (1970-01-01 was a Thursday)
    vd, sd = anchored_vwap(h1, l1, c1, v1, day1)
    vw, _ = anchored_vwap(h1, l1, c1, v1, week1)
    starts_d = np.concatenate([[True], day1[1:] != day1[:-1]])
    starts_w = np.concatenate([[True], week1[1:] != week1[:-1]])
    idx = np.arange(len(t1))
    cnt_d = idx - np.maximum.accumulate(np.where(starts_d, idx, 0)) + 1
    cnt_w = idx - np.maximum.accumulate(np.where(starts_w, idx, 0)) + 1
    last_min = np.asarray(t15, dtype="int64") + M15 - M1
    k = np.searchsorted(t1, last_min)
    k_ok = (k < len(t1))
    k = np.clip(k, 0, len(t1) - 1)
    exact = k_ok & (t1[k] == last_min)
    exp_d = (last_min - (last_min // DAY) * DAY) // M1 + 1
    week_start = (((last_min // DAY) + 3) // 7 * 7 - 3) * DAY
    exp_w = (last_min - week_start) // M1 + 1
    complete = exact & (cnt_d[k] == exp_d) & (cnt_w[k] == exp_w)
    nan = np.full(len(t15), np.nan)
    return (np.where(exact, vd[k], nan), np.where(exact, sd[k], nan), np.where(exact, vw[k], nan), complete)


def features(t15, h, l, c, v, t1, h1, l1, c1, v1, regime4h, close4h, p: CParams) -> CFeatures:
    vwap, sig, wv, complete = vwap_at_15m_closes(t1, h1, l1, c1, v1, t15)
    t15 = np.asarray(t15, dtype="int64")
    close15 = t15 + M15
    k = np.searchsorted(np.asarray(close4h, dtype="int64"), close15, side="right") - 1   # join by CLOSE time
    reg = np.where(k >= 0, np.asarray(regime4h)[np.clip(k, 0, None)], 0)
    mod = ((close15 % DAY) // M1).astype(int)          # minute of day of the 15m CLOSE (= entry time)
    return CFeatures(vwap, sig, wv, complete, atr(h, l, c, p.atr_period), rolling_mean_prev(v, p.volume_lookback),
                     reg, mod, close15 // DAY)


def _time_ok(mod: int, p: CParams) -> bool:
    return p.no_entry_first_minutes <= mod < p.no_entry_after_minute and mod != 0


def signals(symbol: str, t15, o, h, l, c, v, f: CFeatures, p: CParams) -> dict[int, list[EntrySignal]]:
    """C1 and C2 signals at 15m closes + the count of setups each filter removed."""
    c = np.asarray(c, dtype=float)
    h = np.asarray(h, dtype=float)
    l = np.asarray(l, dtype=float)
    v = np.asarray(v, dtype=float)
    out: dict[int, list[EntrySignal]] = {}
    cnt1: dict[str, int] = {"setups": 0, "removed_incomplete_vwap": 0, "removed_time_window": 0,
                            "removed_regime": 0, "removed_weekly_vwap": 0, "signals": 0}
    cnt2: dict[str, int] = {"setups": 0, "removed_incomplete_vwap": 0, "removed_time_window": 0,
                            "removed_regime": 0, "removed_trend_day": 0, "signals": 0}
    r1 = ExitRules(breakeven_r=p.c1_breakeven_r, partial_tp_r=p.c1_tp_r, partial_tp_fraction=p.c1_tp_fraction,
                   chandelier_k=p.c1_chandelier_k, time_stop_bars=p.c1_time_stop, stop_cross_buffer=p.stop_cross_buffer)
    r2 = ExitRules(breakeven_r=p.c2_breakeven_r, time_stop_bars=p.c2_time_stop, stop_cross_buffer=p.stop_cross_buffer)
    n = len(c)
    day = f.day
    # C1 state per direction
    armed = {1: False, -1: False}
    touch: dict[int, Optional[int]] = {1: None, -1: None}
    ext: dict[int, float] = {1: np.inf, -1: -np.inf}
    # C2 trend-day tracking
    run_out, max_run = 0, 0
    for j in range(n):
        if j == 0 or day[j] != day[j - 1]:
            armed = {1: False, -1: False}
            touch = {1: None, -1: None}
            run_out, max_run = 0, 0
        vw, sg = f.vwap[j], f.sigma[j]
        if np.isnan(vw) or np.isnan(f.atr[j]):
            continue
        a = float(f.atr[j])
        # ---- C2 bookkeeping (closes beyond +-2 sigma in a row, this day up to j)
        out_band = c[j] > vw + p.c2_band * sg or c[j] < vw - p.c2_band * sg
        run_out = run_out + 1 if out_band else 0
        max_run = max(max_run, run_out)
        # ---- C1
        if p.c1_enabled:
            for side in (1, -1):
                above = (c[j] - vw) * side > 0
                sig1 = None
                if p.c1_limit_entry:
                    if armed[side] and above:
                        sig1 = ("limit", None)
                else:
                    t0 = touch[side]
                    if t0 is not None and j - t0 > p.c1_setup_max_bars:
                        # expired: a new setup needs a fresh close beyond the VWAP first
                        touch[side] = t0 = None
                        armed[side] = False
                    if t0 is None and armed[side] and ((l[j] <= vw) if side > 0 else (h[j] >= vw)):
                        touch[side] = t0 = j
                        ext[side] = l[j] if side > 0 else h[j]
                    if t0 is not None:
                        ext[side] = min(ext[side], l[j]) if side > 0 else max(ext[side], h[j])
                        if (c[j] - (vw - side * sg)) * side < 0:          # closed beyond -1 sigma: invalid
                            touch[side] = None
                            armed[side] = False
                        elif above and v[j] >= f.vol_avg[j]:
                            sig1 = ("confirm", ext[side])
                            touch[side] = None
                if above:
                    armed[side] = True
                if sig1 is None:
                    continue
                cnt1["setups"] += 1
                if not f.complete[j]:
                    cnt1["removed_incomplete_vwap"] += 1
                    continue
                if not _time_ok(int(f.minute_of_day[j]), p):
                    cnt1["removed_time_window"] += 1
                    continue
                if f.regime[j] != (TREND_UP if side > 0 else TREND_DOWN):
                    cnt1["removed_regime"] += 1
                    continue
                if (c[j] - f.wvwap[j]) * side <= 0:
                    cnt1["removed_weekly_vwap"] += 1
                    continue
                cnt1["signals"] += 1
                kind, extreme = sig1
                es = EntrySignal(strategy="C1", symbol=symbol, side=side, index=j, ref_price=float(c[j]), atr=a,
                                 risk_pct=p.risk_pct, rules=r1, max_cost_fraction=p.max_cost_fraction,
                                 min_stop_atr=p.min_stop_atr,
                                 structure_stop=(extreme - side * p.stop_atr_buffer * a) if extreme is not None else None,
                                 target_r=p.c1_tp_r, min_rr=p.c1_min_rr, leverage=p.leverage)
                if kind == "limit":
                    es.limit_price, es.limit_valid_bars = float(vw), 2
                out.setdefault(j, []).append(es)
        # ---- C2
        if p.c2_enabled and j >= 1 and not np.isnan(f.vwap[j - 1]):
            for side in (1, -1):        # side = trade direction (short after an upper-band rejection)
                if p.c2_limit_entry:
                    band_now = vw - side * p.c2_band * sg
                    cond = (c[j] - band_now) * side > 0       # price inside the band, limit rests at the band
                else:
                    prev_band = f.vwap[j - 1] - side * p.c2_band * f.sigma[j - 1]
                    band_now = vw - side * p.c2_band * sg
                    cond = (c[j - 1] - prev_band) * side < 0 and (c[j] - band_now) * side > 0
                if not cond:
                    continue
                cnt2["setups"] += 1
                if not f.complete[j]:
                    cnt2["removed_incomplete_vwap"] += 1
                    continue
                if not _time_ok(int(f.minute_of_day[j]), p):
                    cnt2["removed_time_window"] += 1
                    continue
                reg_ok = f.regime[j] == RANGE or (p.neutral_c2_half_risk and f.regime[j] == 0)
                if not reg_ok:
                    cnt2["removed_regime"] += 1
                    continue
                if max_run > p.c2_trend_day_max:
                    cnt2["removed_trend_day"] += 1
                    continue
                cnt2["signals"] += 1
                risk = p.risk_pct * (0.5 if f.regime[j] == 0 else 1.0)
                if p.c2_limit_entry:
                    lim = float(band_now)
                    stop = float(vw - side * 3 * sg)
                    es = EntrySignal(strategy="C2", symbol=symbol, side=side, index=j, ref_price=lim, atr=a,
                                     risk_pct=risk, rules=r2, max_cost_fraction=p.max_cost_fraction,
                                     min_stop_atr=p.min_stop_atr, structure_stop=stop, target_price=float(vw),
                                     min_rr=p.c2_min_rr, limit_price=lim, limit_valid_bars=1, leverage=p.leverage)
                else:
                    extreme = min(l[j - 1], l[j]) if side > 0 else max(h[j - 1], h[j])
                    es = EntrySignal(strategy="C2", symbol=symbol, side=side, index=j, ref_price=float(c[j]), atr=a,
                                     risk_pct=risk, rules=r2, max_cost_fraction=p.max_cost_fraction,
                                     min_stop_atr=p.min_stop_atr,
                                     structure_stop=float(extreme - side * p.stop_atr_buffer * a),
                                     target_price=float(vw), min_rr=p.c2_min_rr, leverage=p.leverage)
                out.setdefault(j, []).append(es)
    f.counts = {"C1": cnt1, "C2": cnt2}
    return out


def c1_signal_exit(f: CFeatures, c, n_closes: int) -> Callable[[int, ManagedPosition], Optional[str]]:
    c = np.asarray(c, dtype=float)

    def fn(j: int, pos: ManagedPosition) -> Optional[str]:
        if pos.bars_closed < n_closes - 1 or j < n_closes - 1:
            return None
        for k in range(j - n_closes + 1, j + 1):
            if np.isnan(f.vwap[k]) or (c[k] - f.vwap[k]) * pos.side >= 0:
                return None
        return "vwap_signal_exit"
    return fn


def c2_target_fn(f: CFeatures, half_exit: bool) -> Callable[[int, ManagedPosition], Optional[tuple[float, float]]]:
    def fn(j: int, pos: ManagedPosition) -> Optional[tuple[float, float]]:
        vw = f.vwap[j]
        if np.isnan(vw):
            return None
        if half_exit and not pos.partial_done:
            mid = pos.entry_price + (vw - pos.entry_price) / 2
            return float(mid), 0.5
        return float(vw), 1.0
    return fn


def force_close_override(t15, t1, h1, l1, o1, mh1, ml1, p: CParams) -> Callable[[int], Optional[dict[str, Any]]]:
    """For the 15m bar that contains 23:55 UTC: stops/targets are checked only on the 1m bars
    before 23:55 and the position is closed at the 23:55 1m open (spec 10: from 1m bars)."""
    t15 = np.asarray(t15, dtype="int64")
    t1 = np.asarray(t1, dtype="int64")
    fc = p.force_close_minute

    def fn(i: int) -> Optional[dict[str, Any]]:
        start = int(t15[i])
        mod0 = (start % DAY) // M1
        if not (mod0 <= fc < mod0 + 15):
            return None
        a = int(np.searchsorted(t1, start))
        b = int(np.searchsorted(t1, start - mod0 * M1 + fc * M1))
        if b <= a or b >= len(t1):
            return None
        return {"high": float(np.max(h1[a:b])), "low": float(np.min(l1[a:b])),
                "mark_high": float(np.max(mh1[a:b])), "mark_low": float(np.min(ml1[a:b])),
                "force_exit_price": float(o1[b])}
    return fn
