"""Exit management shared by backtest and live (spec 7.2).

`on_bar_close` is called at every close of the strategy's timeframe and returns the
actions that take effect from the NEXT bar (spec 7, Definitions). Intrabar events
(stop triggered, take-profit filled) come from the exchange live and from the
simulator in the backtest.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass(frozen=True)
class ExitRules:
    breakeven_r: Optional[float] = 1.0
    partial_tp_r: Optional[float] = None        # A: 2.0, C1: 2.0, C2: None (full exit at target)
    partial_tp_fraction: float = 0.0
    chandelier_k: Optional[float] = None        # A: 3 x ATR(22), C1: 2 x ATR(14), C2: None
    time_stop_bars: Optional[int] = None
    time_stop_min_r: float = 0.5
    donchian_exit_n: Optional[int] = None       # A variant: exit on close below Donchian(n) low
    funding_exit_apr: float = 100.0
    funding_exit_consecutive: int = 2
    stop_cross_buffer: float = 0.0005           # fraction (5 bps)


@dataclass
class Action:
    kind: str                 # "set_stop" | "exit" | "set_target"
    price: float = 0.0
    reason: str = ""
    fraction: float = 1.0     # set_target: fraction of the CURRENT position


@dataclass
class ManagedPosition:
    strategy: str
    symbol: str
    side: int                 # +1 long, -1 short
    entry_price: float
    entry_time: int           # open time of the entry bar (ms)
    qty: float
    stop: float
    cost_per_unit: float      # costs used for the breakeven offset (entry+exit fees + slippage)
    initial_qty: float = 0.0
    initial_stop: float = 0.0
    bars_closed: int = 0
    highest: float = 0.0
    lowest: float = 0.0
    time_stop_armed: bool = True
    breakeven_done: bool = False
    partial_done: bool = False
    target: Optional[float] = None
    target_fraction: float = 1.0
    funding_pay_streak: int = 0
    realized: float = 0.0     # pnl of closed parts, before fees
    fees: float = 0.0
    funding: float = 0.0
    signal_time: int = 0
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.initial_qty = self.initial_qty or self.qty
        self.initial_stop = self.initial_stop or self.stop
        self.highest = self.highest or self.entry_price
        self.lowest = self.lowest or self.entry_price

    @property
    def r_per_unit(self) -> float:
        return abs(self.entry_price - self.initial_stop)

    @property
    def initial_risk_cash(self) -> float:
        return self.r_per_unit * self.initial_qty

    def r_at(self, price: float) -> float:
        return (price - self.entry_price) * self.side / self.r_per_unit if self.r_per_unit > 0 else 0.0

    def better(self, a: float, b: float) -> float:
        """The stop level that is better for the position (never moves against it)."""
        return max(a, b) if self.side > 0 else min(a, b)


SignalExit = Callable[[ManagedPosition], Optional[str]]


def on_bar_close(pos: ManagedPosition, rules: ExitRules, *, high: float, low: float, close: float,
                 mark_close: float, atr_trail: Optional[float] = None, donchian_level: Optional[float] = None,
                 signal_exit_reason: Optional[str] = None, dynamic_target: Optional[float] = None,
                 ) -> list[Action]:
    """Decisions at the close of a bar the position was open for (including the entry bar)."""
    acts: list[Action] = []
    pos.bars_closed += 1
    pos.highest = max(pos.highest, high)
    pos.lowest = min(pos.lowest, low)
    r_close = pos.r_at(close)

    # time stop: only the first N bars; one close at >= +0.5R disarms it for good (owner decision)
    if pos.time_stop_armed and rules.time_stop_bars:
        if r_close >= rules.time_stop_min_r:
            pos.time_stop_armed = False
        elif pos.bars_closed >= rules.time_stop_bars:
            return [Action("exit", reason="time_stop")]
    if signal_exit_reason:
        return [Action("exit", reason=signal_exit_reason)]
    if rules.donchian_exit_n and donchian_level is not None:
        if (pos.side > 0 and close < donchian_level) or (pos.side < 0 and close > donchian_level):
            return [Action("exit", reason="donchian_exit")]

    new_stop = pos.stop
    if rules.breakeven_r is not None and not pos.breakeven_done and r_close >= rules.breakeven_r:
        be = pos.entry_price + pos.side * pos.cost_per_unit
        new_stop = pos.better(new_stop, be)
        pos.breakeven_done = True
    if rules.chandelier_k and atr_trail is not None and atr_trail == atr_trail:   # not NaN
        level = (pos.highest - rules.chandelier_k * atr_trail) if pos.side > 0 else \
            (pos.lowest + rules.chandelier_k * atr_trail)
        new_stop = pos.better(new_stop, level)
    if new_stop != pos.stop:
        # the new level must be on the protective side of mark price (with a buffer)
        crossed = (new_stop >= mark_close * (1 - rules.stop_cross_buffer)) if pos.side > 0 else \
            (new_stop <= mark_close * (1 + rules.stop_cross_buffer))
        if crossed:
            return [Action("exit", reason="stop_crossed")]
        acts.append(Action("set_stop", price=new_stop))
    if dynamic_target is not None:
        acts.append(Action("set_target", price=dynamic_target, fraction=1.0))
    return acts


def on_funding(pos: ManagedPosition, rules: ExitRules, paid_apr: float) -> list[Action]:
    """Called at every funding settlement; `paid_apr` > 0 means the position pays."""
    if paid_apr > rules.funding_exit_apr:
        pos.funding_pay_streak += 1
    else:
        pos.funding_pay_streak = 0
    if pos.funding_pay_streak >= rules.funding_exit_consecutive:
        return [Action("exit", reason="funding_exit")]
    return []
