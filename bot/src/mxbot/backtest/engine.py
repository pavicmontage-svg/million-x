"""Portfolio backtest engine for strategies A and C (spec 10).

Conventions (spec 7 Definitions / 10 Realism):
* signals on CLOSED bars; market entries/exits at the next bar's open + slippage
* stops trigger on MARK price bars; stop fills get double slippage; a gap through the
  stop fills at the open
* if a stop and a target are both possible inside one bar, the stop wins
* limit orders fill only when price trades THROUGH the level (maker fee, no slippage)
* R thresholds (breakeven, time stop) on closes; new stops are active from the next bar
* funding is charged on every open position at every settlement
* all risk rules (sizing, portfolio limits, governor) are the live code in mxbot.risk
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np

from ..risk import (CostModel, GovernorConfig, OpenRisk, PortfolioLimits, RiskGovernor, check_portfolio,
                    cost_fraction_of_r, funding_paid_apr, liquidation_ok, open_risk_cash, position_size,
                    reward_risk)
from ..risk.rules import isolated_liquidation_estimate
from ..strategies.exits import Action, ExitRules, ManagedPosition, on_bar_close, on_funding

DAY_MS = 86_400_000


@dataclass
class EntrySignal:
    strategy: str
    symbol: str
    side: int
    index: int                       # bar index of the signal bar (closed)
    ref_price: float                 # signal close (estimate of the entry price for the filters)
    atr: float
    risk_pct: float
    rules: ExitRules
    max_cost_fraction: float
    min_stop_atr: float
    stop_atr_mult: Optional[float] = None      # A: stop = entry - side * mult * ATR
    structure_stop: Optional[float] = None     # C: structural level (>= min_stop_atr away)
    target_r: Optional[float] = None           # partial take profit at +R (A, C1)
    target_price: Optional[float] = None       # C2: VWAP at signal (full exit)
    min_rr: Optional[float] = None
    limit_price: Optional[float] = None        # post-only limit entry (variants)
    limit_valid_bars: int = 0
    leverage: float = 3.0

    def stop_for(self, entry: float) -> float:
        if self.stop_atr_mult is not None:
            return entry - self.side * self.stop_atr_mult * self.atr
        far = entry - self.side * self.min_stop_atr * self.atr
        s = self.structure_stop if self.structure_stop is not None else far
        return min(s, far) if self.side > 0 else max(s, far)


@dataclass
class Stream:
    """One strategy family on one symbol and timeframe (bars + precomputed signals)."""
    family: str                      # "A" or "C"
    symbol: str
    tf_ms: int
    open_time: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    mo: np.ndarray                   # mark price bars (fall back to trade bars if missing)
    mh: np.ndarray
    ml: np.ndarray
    mc: np.ndarray
    signals: dict[int, list[EntrySignal]] = field(default_factory=dict)
    # per-bar arrays used by exits
    atr_trail: dict[str, np.ndarray] = field(default_factory=dict)     # keyed by strategy
    donchian_exit: dict[str, tuple[np.ndarray, np.ndarray]] = field(default_factory=dict)  # (low_n, high_n)
    dynamic_target: dict[str, np.ndarray] = field(default_factory=dict)
    signal_exit: dict[str, Callable[[int, ManagedPosition], Optional[str]]] = field(default_factory=dict)
    dynamic_target_fn: dict[str, Callable[[int, ManagedPosition], Optional[tuple[float, float]]]] = field(
        default_factory=dict)
    # optional per-bar override (C: forced close at 23:55 inside the last 15m bar)
    intrabar_override: Optional[Callable[[int], Optional[dict]]] = None
    priority: int = 0
    cost: Optional[CostModel] = None
    index_by_close: dict[int, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.index_by_close = {int(t) + self.tf_ms: i for i, t in enumerate(self.open_time)}


@dataclass
class Trade:
    strategy: str
    symbol: str
    side: int
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    qty: float
    initial_risk: float
    pnl_gross: float
    fees: float
    funding: float
    pnl_net: float
    r: float
    reason: str
    bars: int
    partial: bool

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class BacktestConfig:
    initial_capital: float = 10_000.0
    capital_cap: float = math.inf
    limits: PortfolioLimits = field(default_factory=PortfolioLimits)
    governor: GovernorConfig = field(default_factory=GovernorConfig)
    liquidation_multiple: float = 2.0
    start_ms: int = 0                # no entries before (warm-up / period start)
    end_ms: int = 2 ** 62            # no entries after; positions closed at the end
    funding_entry_max_apr: float = 50.0


@dataclass
class _Pending:
    sig: EntrySignal
    stream: Stream
    expires_index: int


class Backtest:
    def __init__(self, streams: list[Stream], funding: dict[str, tuple[np.ndarray, np.ndarray]], cfg: BacktestConfig):
        self.streams = sorted(streams, key=lambda s: s.priority)
        self.funding = funding                      # symbol -> (calc_time ms, rate)
        self.cfg = cfg
        self.cash = cfg.initial_capital
        self.positions: dict[str, tuple[ManagedPosition, Stream]] = {}     # symbol -> position (ownership)
        self.pending_limits: dict[str, _Pending] = {}
        self.trades: list[Trade] = []
        self.equity: list[tuple[int, float]] = []
        self.filters: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.last_price: dict[str, float] = {}
        self.gov: Optional[RiskGovernor] = None
        self.killed_at: Optional[int] = None
        self.fees_total = 0.0
        self.funding_total = 0.0
        self._fund_idx: dict[str, int] = {}
        self._funding_times: dict[int, list[str]] = defaultdict(list)
        for sym, (t, _) in funding.items():
            for x in t:
                self._funding_times[int(x)].append(sym)

    # ---- helpers -------------------------------------------------------------------
    def _equity(self) -> float:
        eq = self.cash
        for sym, (p, _) in self.positions.items():
            px = self.last_price.get(sym, p.entry_price)
            eq += (px - p.entry_price) * p.side * p.qty
        return eq

    def _sizing_capital(self) -> float:
        return min(self._equity(), self.cfg.capital_cap)

    def _fee(self, amount: float, ts: int) -> None:
        self.cash -= amount
        self.fees_total += amount
        if self.gov:
            self.gov.on_fee(amount, ts, self._sizing_capital())

    def _last_funding(self, sym: str, ts: int) -> Optional[tuple[float, float]]:
        f = self.funding.get(sym)
        if f is None or len(f[0]) == 0:
            return None
        t, r = f
        k = int(np.searchsorted(t, ts, side="right")) - 1
        if k < 0:
            return None
        interval_h = (t[k] - t[k - 1]) / 3_600_000 if k > 0 else 8.0
        return float(r[k]), max(interval_h, 1.0)

    def _count(self, strategy: str, key: str) -> None:
        self.filters[strategy][key] += 1

    # ---- trade lifecycle -------------------------------------------------------------
    def _close(self, sym: str, price: float, ts: int, reason: str, fee_rate: float) -> None:
        p, st = self.positions.pop(sym)
        pnl = (price - p.entry_price) * p.side * p.qty
        self.cash += pnl
        fee = price * p.qty * fee_rate
        self._fee(fee, ts)
        p.realized += pnl
        p.fees += fee
        net = p.realized - p.fees - p.funding
        t = Trade(p.strategy, sym, p.side, p.entry_time, ts, p.entry_price,
                  price, p.initial_qty, p.initial_risk_cash, p.realized, p.fees, p.funding, net,
                  net / p.initial_risk_cash if p.initial_risk_cash > 0 else 0.0, reason, p.bars_closed,
                  p.partial_done)
        self.trades.append(t)
        if self.gov:
            self.gov.on_trade_closed(p.strategy, net, ts)

    def _intrabar(self, st: Stream, i: int, ts_close: int) -> None:
        sym = st.symbol
        if sym not in self.positions or self.positions[sym][1] is not st:
            return
        p, _ = self.positions[sym]
        cm = st.cost
        ov = st.intrabar_override(i) if st.intrabar_override else None
        hi, lo, mo = st.h[i], st.l[i], st.mo[i]
        mhi, mlo = st.mh[i], st.ml[i]
        if ov:
            hi, lo, mhi, mlo = ov["high"], ov["low"], ov["mark_high"], ov["mark_low"]
        # stop first (gap through the stop fills at the open)
        gap = (mo <= p.stop) if p.side > 0 else (mo >= p.stop)
        hit = (mlo <= p.stop) if p.side > 0 else (mhi >= p.stop)
        if gap or hit:
            base = st.o[i] if gap else p.stop
            fill = base * (1 - p.side * cm.slippage * cm.stop_slippage_mult)
            self._close(sym, fill, ts_close, "stop_gap" if gap else ("stop" if not p.breakeven_done and
                                                                       p.stop == p.initial_stop else "trail_stop"),
                        cm.taker)
            return
        if p.target is not None:
            through = (hi > p.target) if p.side > 0 else (lo < p.target)
            if through:
                q = p.qty if p.target_fraction >= 1 else p.initial_qty * p.target_fraction
                q = min(q, p.qty)
                if q >= p.qty - 1e-12:
                    self._close(sym, p.target, ts_close, "target", cm.maker)
                    return
                pnl = (p.target - p.entry_price) * p.side * q
                self.cash += pnl
                p.realized += pnl
                fee = p.target * q * cm.maker
                self._fee(fee, ts_close)
                p.fees += fee
                p.qty -= q
                p.partial_done = True
                p.target = None
        if ov and ov.get("force_exit_price") is not None:
            px = ov["force_exit_price"] * (1 - p.side * cm.slippage)
            self._close(sym, px, ts_close, "force_close_2355", cm.taker)

    def _apply_actions(self, st: Stream, i: int, ts: int, acts: list[Action]) -> None:
        sym = st.symbol
        if sym not in self.positions:
            return
        p, _ = self.positions[sym]
        cm = st.cost
        nxt = i + 1 if i + 1 < len(st.o) else i
        for a in acts:
            if a.kind == "exit":
                mult = cm.stop_slippage_mult if a.reason == "stop_crossed" else 1.0
                px = (st.o[nxt] if nxt != i else st.c[i]) * (1 - p.side * cm.slippage * mult)
                self._close(sym, px, ts, a.reason, cm.taker)
                return
            if a.kind == "set_stop":
                p.stop = a.price
            elif a.kind == "set_target":
                p.target, p.target_fraction = a.price, a.fraction

    def _try_entry(self, st: Stream, sig: EntrySignal, ts: int, fill_price: Optional[float] = None,
                   maker: bool = False) -> bool:
        strat, sym, cm = sig.strategy, st.symbol, st.cost
        if ts < self.cfg.start_ms or ts > self.cfg.end_ms:
            self._count(strat, "outside_period")
            return False
        if sym in self.positions or (sym in self.pending_limits and fill_price is None):
            self._count(strat, "symbol_owned")
            return False
        # spec 7.1 filters (estimated with the signal close)
        est_entry = sig.limit_price if sig.limit_price is not None else sig.ref_price
        stop_est = sig.stop_for(est_entry)
        ecm = CostModel(cm.maker, cm.maker, 0.0, 1.0) if sig.limit_price is not None else cm
        costs = ecm.entry_cost_per_unit(est_entry) + cm.stop_exit_cost_per_unit(stop_est)
        if costs / max(abs(est_entry - stop_est), 1e-12) > sig.max_cost_fraction:
            self._count(strat, "cost_filter")
            return False
        if sig.min_rr is not None:
            tgt = sig.target_price if sig.target_price is not None else \
                est_entry + sig.side * (sig.target_r or 2.0) * abs(est_entry - stop_est)
            if (abs(tgt - est_entry) - costs) / (abs(est_entry - stop_est) + costs) < sig.min_rr:
                self._count(strat, "rr_filter")
                return False
        lf = self._last_funding(sym, ts)
        if lf and funding_paid_apr(sig.side, lf[0], lf[1]) > self.cfg.funding_entry_max_apr:
            self._count(strat, "funding_filter")
            return False
        reason = self.gov.entry_block_reason(strat, sym, ts) if self.gov else None
        if reason:
            self._count(strat, reason)
            return False
        if fill_price is None and sig.limit_price is not None:
            # place a post-only limit order; it fills later only if price trades through it
            self.pending_limits[sym] = _Pending(sig, st, sig.index + sig.limit_valid_bars)
            self._count(strat, "limit_placed")
            return True
        nxt = sig.index + 1
        if fill_price is None:
            if nxt >= len(st.o):
                return False
            fill = st.o[nxt] * (1 + sig.side * cm.slippage)
        else:
            fill = fill_price
        stop = sig.stop_for(fill)
        cap = self._sizing_capital()
        qty = position_size(cap, sig.risk_pct, fill, stop, risk_multiplier=self.gov.risk_multiplier())
        if qty <= 0:
            self._count(strat, "size_zero")
            return False
        notional = qty * fill
        risks = [OpenRisk(p.strategy, s, p.side, open_risk_cash(p.side, p.qty, p.entry_price, p.stop, so.cost),
                          p.qty * p.entry_price) for s, (p, so) in self.positions.items()]
        used_margin = sum(r.notional / sig.leverage for r in risks)
        new = OpenRisk(strat, sym, sig.side, open_risk_cash(sig.side, qty, fill, stop, cm), notional)
        why = check_portfolio(new, risks, cap, self.cfg.limits, leverage=sig.leverage, used_margin=used_margin,
                              margin_balance=self._equity())
        if why:
            self._count(strat, why)
            return False
        liq = isolated_liquidation_estimate(sig.side, fill, sig.leverage)
        if not liquidation_ok(sig.side, fill, stop, liq, self.cfg.liquidation_multiple):
            self._count(strat, "liquidation_distance")
            return False
        cost_unit = (fill * cm.maker if maker else cm.entry_cost_per_unit(fill)) + cm.stop_exit_cost_per_unit(stop)
        p = ManagedPosition(strat, sym, sig.side, fill, int(st.open_time[min(nxt, len(st.o) - 1)]), qty, stop,
                            cost_unit, signal_time=ts)
        if sig.target_r:
            p.target = fill + sig.side * sig.target_r * abs(fill - stop)
            p.target_fraction = sig.rules.partial_tp_fraction
        if sig.target_price is not None:
            p.target, p.target_fraction = sig.target_price, 1.0
        p.meta["rules"] = sig.rules
        self.positions[sym] = (p, st)
        self._fee(fill * qty * (cm.maker if maker else cm.taker), ts)
        p.fees += fill * qty * (cm.maker if maker else cm.taker)
        self.gov.on_entry(strat, sym)
        self._count(strat, "entered")
        return True

    def _check_limit_fill(self, st: Stream, i: int, ts_close: int) -> None:
        sym = st.symbol
        pend = self.pending_limits.get(sym)
        if pend is None or pend.stream is not st:
            return
        sig = pend.sig
        if i <= sig.index:
            return
        if i > pend.expires_index:
            del self.pending_limits[sym]
            self._count(sig.strategy, "limit_expired")
            return
        through = (st.l[i] < sig.limit_price) if sig.side > 0 else (st.h[i] > sig.limit_price)
        if not through:
            return
        del self.pending_limits[sym]
        if self._try_entry(st, sig, ts_close, fill_price=sig.limit_price, maker=True):
            # conservative: the rest of the fill bar may already hit the new stop
            p, _ = self.positions[sym]
            p.entry_time = int(st.open_time[i])
            hit = (st.ml[i] <= p.stop) if p.side > 0 else (st.mh[i] >= p.stop)
            if hit:
                cm = st.cost
                self._close(sym, p.stop * (1 - p.side * cm.slippage * cm.stop_slippage_mult), ts_close,
                            "stop", cm.taker)

    # ---- main loop ---------------------------------------------------------------------
    def run(self) -> "Backtest":
        closes: dict[int, list[tuple[Stream, int]]] = defaultdict(list)
        for st in self.streams:
            for t_close, i in st.index_by_close.items():
                closes[t_close].append((st, i))
        times = sorted(set(closes) | set(self._funding_times))
        if not times:
            return self
        self.gov = RiskGovernor(self.cfg.governor, self.cfg.initial_capital, times[0])
        for ts in times:
            items = closes.get(ts, [])
            # 1) intrabar events of the bars that just closed
            for st, i in items:
                self._check_limit_fill(st, i, ts)
                self._intrabar(st, i, ts)
                self.last_price[st.symbol] = float(st.c[i])
            # 2) funding settlements at ts
            for sym in self._funding_times.get(ts, []):
                if sym in self.positions:
                    p, st = self.positions[sym]
                    lf = self._last_funding(sym, ts)
                    if lf:
                        px = self.last_price.get(sym, p.entry_price)
                        amt = p.side * p.qty * px * lf[0]
                        self.cash -= amt
                        p.funding += amt
                        self.funding_total += amt
                        acts = on_funding(p, p.meta["rules"], funding_paid_apr(p.side, lf[0], lf[1]))
                        if acts:
                            j = st.index_by_close.get(ts)
                            if j is not None:
                                self._apply_actions(st, j, ts, acts)
                            else:
                                p.meta["exit_next"] = "funding_exit"
            # 3) equity + governor
            eq = self._equity()
            self.equity.append((ts, eq))
            if self.killed_at is None:
                for ev in self.gov.on_equity(ts, eq):
                    if ev.kind == "kill":
                        self.killed_at = ts
                        for sym in list(self.positions):
                            p, st = self.positions[sym]
                            cm = st.cost
                            self._close(sym, self.last_price[sym] * (1 - p.side * cm.slippage * cm.stop_slippage_mult),
                                        ts, "kill_switch", cm.taker)
                        self.pending_limits.clear()
            # 4) decisions at the close: exits first, then new signals (A before C)
            for st, i in items:
                sym = st.symbol
                if sym in self.positions and self.positions[sym][1] is st:
                    p, _ = self.positions[sym]
                    if p.meta.pop("exit_next", None):
                        self._apply_actions(st, i, ts, [Action("exit", reason="funding_exit")])
                        continue
                    rules: ExitRules = p.meta["rules"]
                    don = st.donchian_exit.get(p.strategy)
                    don_level = None
                    if don is not None:
                        don_level = float(don[0][i] if p.side > 0 else don[1][i])
                    trail = st.atr_trail.get(p.strategy)
                    dyn = st.dynamic_target.get(p.strategy)
                    sx = st.signal_exit.get(p.strategy)
                    acts = on_bar_close(p, rules, high=float(st.h[i]), low=float(st.l[i]), close=float(st.c[i]),
                                        mark_close=float(st.mc[i]),
                                        atr_trail=float(trail[i]) if trail is not None else None,
                                        donchian_level=don_level,
                                        signal_exit_reason=sx(i, p) if sx else None,
                                        dynamic_target=float(dyn[i]) if dyn is not None else None)
                    dfn = st.dynamic_target_fn.get(p.strategy)
                    if dfn is not None and sym in self.positions and not any(a.kind == "exit" for a in acts):
                        tg = dfn(i, p)
                        if tg is not None:
                            acts.append(Action("set_target", price=tg[0], fraction=tg[1]))
                    self._apply_actions(st, i, ts, acts)
                if self.killed_at is not None:
                    continue
                for sig in st.signals.get(i, []):
                    self._count(sig.strategy, "signals")
                    if self._try_entry(st, sig, ts):
                        break
        # close what is still open at the end of the data
        for sym in list(self.positions):
            p, st = self.positions[sym]
            self._close(sym, self.last_price.get(sym, p.entry_price), times[-1], "end_of_data", st.cost.taker)
        return self
