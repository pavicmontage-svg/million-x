"""Paper executor: the same position logic as live, but fills are simulated at live mark
prices and nothing is sent to the exchange (spec 6: 'paper' = signals without orders)."""
from __future__ import annotations

import dataclasses
import logging
from typing import Any, Optional

from ..risk import CostModel
from ..runtime.clock import now_ms
from ..storage.db import LiveState, Store
from ..strategies.exits import ExitRules, ManagedPosition
from .orders import LivePosition

log = logging.getLogger("mxbot.paper")


class PaperExecutor:
    mode = "paper"

    def __init__(self, store: Store, notifier: Any, costs: dict[str, CostModel], capital: float):
        self.store = store
        self.live = LiveState(store)
        self.notify = notifier
        self.costs = costs
        self.cash = capital
        self.marks: dict[str, float] = {}
        self.blocked: dict[str, str] = {}
        self.on_trade = None                         # callback(strategy, net pnl) -> governor

    def equity(self, positions: list[LivePosition]) -> float:
        eq = self.cash
        for lp in positions:
            mp = lp.mp
            eq += (self.marks.get(mp.symbol, mp.entry_price) - mp.entry_price) * mp.side * mp.qty
        return eq

    async def open_position(self, *, strategy: str, symbol: str, side: int, qty: float, signal_ms: int, stop_fn,
                            rules: ExitRules, target_r: Optional[float], target_fraction: float,
                            target_price: Optional[float], cost_fn) -> Optional[LivePosition]:
        intent_id = f"{strategy}|{symbol}|{signal_ms}"
        if not self.live.create_intent(intent_id, strategy, symbol, side, signal_ms, "paper", qty, {}):
            return None
        cm = self.costs[symbol]
        mark = self.marks.get(symbol)
        if not mark or qty <= 0:
            self.live.set_intent(intent_id, "failed", why="no mark price")
            return None
        fill = mark * (1 + side * cm.slippage)
        stop = stop_fn(fill)
        fee = fill * qty * cm.taker
        self.cash -= fee
        mp = ManagedPosition(strategy, symbol, side, fill, now_ms(), qty, stop, cost_fn(fill, stop), signal_time=signal_ms)
        mp.fees = fee
        lp = LivePosition(mp, rules=dataclasses.asdict(rules))
        if target_r or target_price is not None:
            mp.target = target_price if target_price is not None else fill + side * target_r * abs(fill - stop)
            mp.target_fraction = 1.0 if target_price is not None else target_fraction
        lp.pid = self.live.open_position(strategy, symbol, side, lp.state())
        self.live.set_intent(intent_id, "filled", fill=fill)
        await self.notify.send(f"[PAPER] ULAZ {strategy} {symbol} {'LONG' if side > 0 else 'SHORT'} {qty:.6g} @ "
                               f"{fill:.6g}, stop {stop:.6g}", "trade")
        return lp

    async def replace_stop(self, lp: LivePosition, price: float) -> bool:
        lp.mp.stop = price
        self.live.save_position(lp.pid, lp.state())
        return True

    async def set_take_profit(self, lp: LivePosition, price: float, fraction: float) -> None:
        lp.mp.target, lp.mp.target_fraction = price, fraction
        self.live.save_position(lp.pid, lp.state())

    async def exit_position(self, lp: LivePosition, reason: str, price: Optional[float] = None,
                            stop_fill: bool = False) -> None:
        mp, cm = lp.mp, self.costs[lp.mp.symbol]
        px = price if price is not None else self.marks.get(mp.symbol, mp.entry_price)
        px *= 1 - mp.side * cm.slippage * (cm.stop_slippage_mult if stop_fill else 1)
        pnl = (px - mp.entry_price) * mp.side * mp.qty
        fee = px * mp.qty * cm.taker
        self.cash += pnl - fee
        mp.realized += pnl
        mp.fees += fee
        net = mp.realized - mp.fees - mp.funding
        r = net / mp.initial_risk_cash if mp.initial_risk_cash > 0 else 0.0
        self.live.add_trade(strategy=mp.strategy, symbol=mp.symbol, side=mp.side, entry_ms=mp.entry_time,
                            exit_ms=now_ms(), entry_price=mp.entry_price, exit_price=px, qty=mp.initial_qty,
                            initial_risk=mp.initial_risk_cash, pnl_net=net, r=r, fees=mp.fees, funding=mp.funding,
                            reason=reason, mode="paper")
        self.live.close_position(lp.pid)
        lp.mp.qty = 0
        if self.on_trade is not None:
            self.on_trade(mp.strategy, net)
        await self.notify.send(f"[PAPER] IZLAZ {mp.strategy} {mp.symbol} ({reason}) @ {px:.6g}, R {r:+.2f}", "trade")

    async def on_mark(self, symbol: str, price: float, positions: list[LivePosition]) -> None:
        """Intrabar simulation: stop first, then take profit (same convention as the backtest)."""
        self.marks[symbol] = price
        for lp in list(positions):
            mp = lp.mp
            if mp.symbol != symbol or mp.qty <= 0:
                continue
            if (mp.side > 0 and price <= mp.stop) or (mp.side < 0 and price >= mp.stop):
                await self.exit_position(lp, "stop" if mp.stop == mp.initial_stop else "trail_stop", price=mp.stop,
                                         stop_fill=True)
                continue
            if mp.target is not None and ((mp.side > 0 and price > mp.target) or (mp.side < 0 and price < mp.target)):
                cm = self.costs[symbol]
                q = mp.qty if mp.target_fraction >= 1 else min(mp.qty, mp.initial_qty * mp.target_fraction)
                if q >= mp.qty - 1e-12:
                    await self.exit_position(lp, "target", price=mp.target / (1 - mp.side * cm.slippage))
                    continue
                tp = mp.target
                pnl = (tp - mp.entry_price) * mp.side * q
                fee = tp * q * cm.maker
                self.cash += pnl - fee
                mp.realized += pnl
                mp.fees += fee
                mp.qty -= q
                mp.partial_done = True
                mp.target = None
                self.live.save_position(lp.pid, lp.state())
                await self.notify.send(f"[PAPER] djelomični TP {mp.symbol} {q:.6g} @ {tp:.6g}", "trade")
