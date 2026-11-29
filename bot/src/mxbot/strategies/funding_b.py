"""Strategy B - funding / basis arbitrage: long spot + short perp (spec 8.4).

The decision functions (`funding_stats`, `universe_reason`, `entry_reason`,
`exit_reason`) are shared by the backtest and the live bot. `simulate` is the
backtest: point-in-time universe, real funding history, 1h prices for both legs,
costs on both legs at entry and exit, the 20 % protective stop on the short leg.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

HOUR = 3_600_000
DAY = 86_400_000


@dataclass(frozen=True)
class BParams:
    min_perp_qv: float = 50e6
    min_spot_qv: float = 10e6
    min_listing_days: int = 60
    entry_avg72_apr: float = 25.0
    entry_last_apr: float = 15.0
    holding_days: float = 14.0
    decay: float = 0.5
    cost_cover: float = 1.5
    max_perp_discount: float = 0.001
    per_symbol_pct: float = 8.0
    max_symbols: int = 5
    total_pct: float = 30.0
    protective_stop: float = 0.20
    exit_avg24_apr: float = 5.0
    min_hold_hours: float = 24.0
    spot_fee: float = 0.001
    perp_taker: float = 0.0005
    slippage: float = 0.0005
    stop_slip_mult: float = 2.0
    delist_notice_days: int = 7

    @classmethod
    def from_settings(cls, s) -> "BParams":
        b, c, r = s.strategy_b, s.costs, s.risk
        return cls(min_perp_qv=b.min_perp_quote_volume_24h, min_spot_qv=b.min_spot_quote_volume_24h,
                   min_listing_days=b.min_listing_days, entry_avg72_apr=b.entry_avg_apr_72h_min_pct,
                   entry_last_apr=b.entry_last_apr_min_pct, holding_days=b.planned_holding_days,
                   decay=b.funding_decay_assumption, cost_cover=b.cost_cover_multiple,
                   max_perp_discount=b.max_perp_discount_pct / 100, per_symbol_pct=r.b_per_symbol_notional_pct,
                   max_symbols=r.b_max_symbols, total_pct=r.b_total_notional_pct,
                   protective_stop=b.protective_stop_pct / 100, exit_avg24_apr=b.exit_avg_apr_24h_max_pct,
                   min_hold_hours=b.min_holding_hours, spot_fee=c.spot_fee_pct / 100,
                   perp_taker=c.futures_taker_fee_pct / 100, slippage=c.slippage_bps_other / 10_000,
                   stop_slip_mult=c.stop_slippage_multiplier)

    @property
    def round_trip_costs(self) -> float:
        """Both legs, entry and exit, fees + slippage, as a fraction of one leg's notional."""
        return 2 * (self.spot_fee + self.perp_taker) + 4 * self.slippage


@dataclass
class FundingStats:
    avg72_apr: float
    avg24_apr: float
    sum24: float
    last_apr: float
    interval_h: float


def funding_stats(times: np.ndarray, rates: np.ndarray, now_ms: int) -> Optional[FundingStats]:
    """APR from the settlements up to `now_ms` (interval derived from settlement spacing)."""
    k = int(np.searchsorted(times, now_ms, side="right"))
    if k < 2:
        return None
    t, r = times[:k], rates[:k]
    interval_h = max((t[-1] - t[-2]) / HOUR, 1.0)
    w72 = r[t > now_ms - 72 * HOUR]
    w24 = r[t > now_ms - 24 * HOUR]
    return FundingStats(avg72_apr=float(w72.sum() / 3 * 365 * 100), avg24_apr=float(w24.sum() * 365 * 100),
                        sum24=float(w24.sum()), last_apr=float(r[-1] * (24 / interval_h) * 365 * 100),
                        interval_h=interval_h)


def universe_reason(*, perp_qv: float, spot_qv: float, listed_days: float, p: BParams) -> Optional[str]:
    if listed_days < p.min_listing_days:
        return "listing_age"
    if perp_qv < p.min_perp_qv:
        return "perp_volume"
    if spot_qv < p.min_spot_qv:
        return "spot_volume"
    return None


def expected_funding(avg72_apr: float, p: BParams) -> float:
    """Funding over the planned hold if it falls to `decay` x the 72h average (fraction)."""
    return avg72_apr / 100 * p.decay * p.holding_days / 365


def entry_reason(fs: FundingStats, perp_px: float, spot_px: float, p: BParams) -> Optional[str]:
    if fs.avg72_apr < p.entry_avg72_apr or fs.last_apr < p.entry_last_apr:
        return "prefilter_funding"
    if expected_funding(fs.avg72_apr, p) < p.cost_cover * p.round_trip_costs:
        return "cost_test"
    if perp_px < spot_px * (1 - p.max_perp_discount):
        return "perp_discount"
    return None


def exit_reason(fs: FundingStats, held_hours: float, p: BParams) -> Optional[str]:
    if held_hours < p.min_hold_hours:
        return None
    if fs.avg24_apr < p.exit_avg24_apr:
        return "funding_low"
    if fs.sum24 < 0:
        return "funding_negative"
    return None


# ---- backtest ---------------------------------------------------------------------------

@dataclass
class SymbolData:
    symbol: str
    funding_t: np.ndarray
    funding_r: np.ndarray
    day: np.ndarray                 # daily open times (perp)
    perp_qv: np.ndarray
    spot_day: np.ndarray
    spot_qv: np.ndarray
    first_ms: int
    last_ms: int
    h_t: Optional[np.ndarray] = None     # 1h perp open time
    h_po: Optional[np.ndarray] = None    # perp open
    h_pc: Optional[np.ndarray] = None    # perp close
    h_mh: Optional[np.ndarray] = None    # perp mark high
    s_t: Optional[np.ndarray] = None     # 1h spot open time
    s_o: Optional[np.ndarray] = None
    s_c: Optional[np.ndarray] = None
    spot_last_ms: Optional[int] = None   # last spot trading day (spot delisting also ends the trade)

    def trading_end_ms(self) -> int:
        return min(self.last_ms, self.spot_last_ms) if self.spot_last_ms else self.last_ms


@dataclass
class BPosition:
    symbol: str
    qty: float
    entry_ms: int
    spot_entry: float
    perp_entry: float
    fees: float = 0.0
    funding: float = 0.0
    stop: float = 0.0


@dataclass
class BTrade:
    symbol: str
    entry_ms: int
    exit_ms: int
    notional: float
    funding: float
    basis_pnl: float
    fees: float
    pnl_net: float
    reason: str
    hours: float

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class BResult:
    trades: list[BTrade] = field(default_factory=list)
    equity: list[tuple[int, float]] = field(default_factory=list)
    filters: dict[str, int] = field(default_factory=dict)
    checks: int = 0


def _price_at(t_arr, v_arr, ts: int) -> Optional[float]:
    if t_arr is None or len(t_arr) == 0:
        return None
    k = int(np.searchsorted(t_arr, ts))
    if k < len(t_arr) and t_arr[k] == ts:
        return float(v_arr[k])
    return None


def _last_close(t_arr, c_arr, ts: int) -> Optional[float]:
    if t_arr is None or len(t_arr) == 0:
        return None
    k = int(np.searchsorted(t_arr, ts, side="right")) - 1
    return float(c_arr[k]) if k >= 0 else None


def simulate(data: dict[str, SymbolData], p: BParams, *, capital: float, start_ms: int, end_ms: int,
             data_end_ms: int) -> BResult:
    res = BResult()
    f = res.filters
    cash = 0.0                                    # B's pnl account (capital is the sizing base)
    pos: dict[str, BPosition] = {}

    def bump(k: str) -> None:
        f[k] = f.get(k, 0) + 1

    events: list[tuple[int, str]] = []
    for sym, d in data.items():
        for t in d.funding_t:
            if start_ms <= t <= end_ms:
                events.append((int(t), sym))
    events.sort()

    def mtm(ts: int) -> float:
        val = cash
        for s, ps in pos.items():
            d = data[s]
            pp, sp = _last_close(d.h_t, d.h_pc, ts), _last_close(d.s_t, d.s_c, ts)
            if pp is not None and sp is not None:
                val += (sp - ps.spot_entry) * ps.qty + (ps.perp_entry - pp) * ps.qty
        return val

    def close(sym: str, ts: int, reason: str, perp_fill: Optional[float] = None) -> None:
        nonlocal cash
        ps, d = pos.pop(sym), data[sym]
        po = _price_at(d.h_t, d.h_po, ts) or _last_close(d.h_t, d.h_pc, ts)
        so = _price_at(d.s_t, d.s_o, ts) or _last_close(d.s_t, d.s_c, ts)
        if po is None or so is None:
            po, so = ps.perp_entry, ps.spot_entry
        perp_exit = perp_fill if perp_fill is not None else po * (1 + p.slippage)
        spot_exit = so * (1 - p.slippage)
        basis = (spot_exit - ps.spot_entry) * ps.qty + (ps.perp_entry - perp_exit) * ps.qty
        fees = spot_exit * ps.qty * p.spot_fee + perp_exit * ps.qty * p.perp_taker
        cash += basis - fees
        ps.fees += fees
        res.trades.append(BTrade(sym, ps.entry_ms, ts, ps.qty * ps.spot_entry, ps.funding, basis, ps.fees,
                                 ps.funding + basis - ps.fees, reason, (ts - ps.entry_ms) / HOUR))

    last_stop_check: dict[str, int] = {}
    last_eq = -10 ** 18

    def delist_time(d: SymbolData) -> Optional[int]:
        """Announcement time, approximated as `delist_notice_days` before the last trading day of
        EITHER leg (perp or spot). Known only from then on: no earlier blocking (no lookahead)."""
        end = d.trading_end_ms()
        return end - p.delist_notice_days * DAY if end < data_end_ms - 3 * DAY else None

    for ts, sym in events:
        d = data[sym]
        for s in list(pos):
            ds, ps = data[s], pos[s]
            if ds.h_t is None:
                continue
            # protective stop on the short leg (mark price): only 1h bars that CLOSED before ts
            a = int(np.searchsorted(ds.h_t, last_stop_check.get(s, ps.entry_ms), side="left"))
            b = int(np.searchsorted(ds.h_t, ts - HOUR, side="right"))
            hit = np.nonzero(ds.h_mh[a:b] >= ps.stop)[0] if b > a else []
            last_stop_check[s] = max(last_stop_check.get(s, ps.entry_ms), ts)
            if len(hit):
                k = a + int(hit[0])
                fill = max(ds.h_po[k], ps.stop) * (1 + p.slippage * p.stop_slip_mult)
                close(s, int(ds.h_t[k]) + HOUR, "protective_stop", perp_fill=fill)
                continue
            # delisting: forced exit even when the symbol has no more funding events
            dl = delist_time(ds)
            if dl is not None and ts >= dl and s != sym:
                close(s, (dl // HOUR) * HOUR, "delisting")
        # funding settlement for an open position
        if sym in pos:
            ps = pos[sym]
            k = int(np.searchsorted(d.funding_t, ts))
            rate = float(d.funding_r[k])
            px = _price_at(d.h_t, d.h_po, ts) or _last_close(d.h_t, d.h_pc, ts) or ps.perp_entry
            amt = rate * ps.qty * px                    # the short receives positive funding
            cash += amt
            ps.funding += amt
        if ts - last_eq >= 4 * HOUR:
            res.equity.append((ts, mtm(ts)))
            last_eq = ts
        res.checks += 1
        delist_at = delist_time(d)
        if sym in pos:
            ps = pos[sym]
            fs = funding_stats(d.funding_t, d.funding_r, ts)
            if fs is None:
                continue
            why = "delisting" if (delist_at is not None and ts >= delist_at) else \
                exit_reason(fs, (ts - ps.entry_ms) / HOUR, p)
            if why:
                close(sym, ts, why)
            continue
        # ---- entry (cheap universe checks first)
        if delist_at is not None and ts >= delist_at:
            bump("delisting_announced")
            continue
        di = int(np.searchsorted(d.day, (ts // DAY) * DAY)) - 1          # previous full day
        si = int(np.searchsorted(d.spot_day, (ts // DAY) * DAY)) - 1
        if di < 0 or si < 0:
            bump("no_volume_data")
            continue
        why = universe_reason(perp_qv=float(d.perp_qv[di]), spot_qv=float(d.spot_qv[si]),
                              listed_days=(ts - d.first_ms) / DAY, p=p)
        if why:
            bump("universe_" + why)
            continue
        fs = funding_stats(d.funding_t, d.funding_r, ts)
        if fs is None:
            continue
        if fs.avg72_apr < p.entry_avg72_apr or fs.last_apr < p.entry_last_apr:
            bump("prefilter_funding")
            continue
        if expected_funding(fs.avg72_apr, p) < p.cost_cover * p.round_trip_costs:
            bump("cost_test")
            continue
        po, so = _price_at(d.h_t, d.h_po, ts), _price_at(d.s_t, d.s_o, ts)
        if po is None or so is None:
            bump("no_hourly_data")
            continue
        if po < so * (1 - p.max_perp_discount):
            bump("perp_discount")
            continue
        if len(pos) >= p.max_symbols:
            bump("max_symbols")
            continue
        deployed = sum(x.qty * x.spot_entry for x in pos.values())
        notional = min(capital * p.per_symbol_pct / 100, capital * p.total_pct / 100 - deployed)
        if notional < capital * 0.01:
            bump("total_limit")
            continue
        spot_fill, perp_fill = so * (1 + p.slippage), po * (1 - p.slippage)
        qty = notional / spot_fill
        fees = notional * p.spot_fee + qty * perp_fill * p.perp_taker
        cash -= fees
        pos[sym] = BPosition(sym, qty, ts, spot_fill, perp_fill, fees=fees, stop=perp_fill * (1 + p.protective_stop))
        last_stop_check[sym] = ts
        bump("entered")
    for s in list(pos):
        close(s, min(end_ms, data[s].last_ms), "end_of_period")
    res.equity.append((end_ms, cash))
    return res
