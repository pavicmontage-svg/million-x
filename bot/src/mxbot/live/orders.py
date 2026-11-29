"""Order manager for A/C positions on USD-M futures (spec 6, 7.2, 9).

Rules enforced here:
* entry intent is stored BEFORE sending; one entry per (strategy, symbol, signal candle)
* a lost entry response is resolved by lookup, never resent blindly
* the stop is on the exchange within 10 s of the fill, else the position is closed
* stop replacement: new stop first, old cancelled after confirmation; if Binance refuses
  a second reduceOnly stop (-2022) -> cancel-then-place; if that fails -> close
* -2021 (level already crossed) or -1008 on a stop -> close with a reduceOnly market order
* every non-entry order is reduceOnly with the quantity read from the exchange
* when a position reaches 0: cancel every remaining order (regular + algo) and verify
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from ..exchange.base import OrderResolution, Side
from ..exchange.errors import (ExchangeError, OrderNotFound, OrderWouldImmediatelyTrigger, ReduceOnlyRejected,
                               Throttled, UnknownExecutionStatus)
from ..exchange.filters import D, round_price, round_qty_down
from ..exchange.ids import BOT_PREFIX, make_client_id
from ..runtime.clock import now_ms
from ..storage.db import LiveState, Store
from ..strategies.exits import ExitRules, ManagedPosition

log = logging.getLogger("mxbot.orders")


@dataclass
class LivePosition:
    mp: ManagedPosition
    pid: int = 0
    stop_cid: str = ""
    stop_version: int = 0
    tp_cid: str = ""
    tp_version: int = 0
    rules: dict[str, Any] = field(default_factory=dict)

    def state(self) -> dict[str, Any]:
        d = dataclasses.asdict(self.mp)
        d.pop("meta", None)
        return {"mp": d, "stop_cid": self.stop_cid, "stop_version": self.stop_version, "tp_cid": self.tp_cid,
                "tp_version": self.tp_version, "rules": self.rules}

    @classmethod
    def from_state(cls, pid: int, st: dict[str, Any]) -> "LivePosition":
        mp = ManagedPosition(**st["mp"])
        return cls(mp, pid, st.get("stop_cid", ""), st.get("stop_version", 0), st.get("tp_cid", ""),
                   st.get("tp_version", 0), st.get("rules", {}))

    def exit_rules(self) -> ExitRules:
        return ExitRules(**self.rules) if self.rules else ExitRules()


class OrderManager:
    def __init__(self, futures: Any, store: Store, notifier: Any, *, mode: str = "demo",
                 stop_confirm_timeout_s: float = 10.0, working_type: str = "MARK_PRICE",
                 price_protect: bool = False, take_profit_mode: str = "limit"):
        self.f = futures
        self.store = store
        self.live = LiveState(store)
        self.notify = notifier
        self.mode = mode
        self.timeout = stop_confirm_timeout_s
        self.working_type = working_type
        self.price_protect = price_protect
        self.tp_mode = take_profit_mode
        self.blocked: dict[str, str] = {}            # symbol -> reason (no new entries)
        self.on_trade = None                         # callback(strategy, net pnl) -> governor
        self.locks: dict[str, asyncio.Lock] = {}
        self.max_orders_per_minute = 30
        self._order_times: list[float] = []
        self.order_brake_until = 0.0

    def _count_order(self) -> None:
        import time as _t
        now = _t.time()
        self._order_times = [t for t in self._order_times if now - t < 60] + [now]
        if len(self._order_times) > self.max_orders_per_minute and self.order_brake_until < now:
            self.order_brake_until = now + 60
            asyncio.ensure_future(self.notify.send(
                f"Kočnica: više od {self.max_orders_per_minute} naloga u minuti – novi ulazi pauzirani.", "warning"))

    def entries_braked(self) -> bool:
        import time as _t
        return _t.time() < self.order_brake_until

    def lock(self, symbol: str) -> asyncio.Lock:
        return self.locks.setdefault(symbol, asyncio.Lock())

    async def _info(self, symbol: str):
        return (await self.f.symbols())[symbol]

    async def _position_qty(self, symbol: str) -> Decimal:
        return await self.f.position_amount(symbol)

    # ---- entry ------------------------------------------------------------------------
    async def open_position(self, *, strategy: str, symbol: str, side: int, qty: float, signal_ms: int,
                            stop_fn, rules: ExitRules, target_r: Optional[float], target_fraction: float,
                            target_price: Optional[float], cost_fn) -> Optional[LivePosition]:
        """`stop_fn(fill) -> stop`, `cost_fn(fill, stop) -> cost per unit` (breakeven offset)."""
        intent_id = f"{strategy}|{symbol}|{signal_ms}"
        cid = make_client_id(BOT_PREFIX, strategy, symbol, signal_ms, "in")
        info = await self._info(symbol)
        q = round_qty_down(D(qty), info.market_step_size or info.step_size)
        if q <= 0 or q < info.market_min_qty:
            log.info("%s %s: size %s below minimum, no trade", strategy, symbol, q)
            return None
        if not self.live.create_intent(intent_id, strategy, symbol, side, signal_ms, cid, q, {}):
            log.warning("intent %s already exists: not entering twice", intent_id)
            return None
        async with self.lock(symbol):
            before = await self._position_qty(symbol)
            self.store.record_order(cid, market="futures", symbol=symbol, strategy=strategy, purpose="entry",
                                    side=Side.BUY.value if side > 0 else Side.SELL.value, type="MARKET", qty=q)
            self.live.set_intent(intent_id, "sending")
            if self.entries_braked():
                self.live.set_intent(intent_id, "failed", why="order rate brake")
                return None
            self._count_order()
            res = await self.f.place_order(symbol, Side.BUY if side > 0 else Side.SELL, "MARKET", q, cid)
            if res.resolution is OrderResolution.NOT_FOUND:
                self.live.set_intent(intent_id, "failed", why="not found after lost response")
                self.store.update_order(cid, "NOT_FOUND")
                return None
            if res.resolution is OrderResolution.UNRESOLVED or res.order is None:
                after = await self._position_qty(symbol)
                if after == before:
                    self.live.set_intent(intent_id, "unresolved", why=res.error)
                    self.blocked[symbol] = "unresolved entry"
                    await self.notify.send(f"{symbol}: status ulaza nepoznat, simbol blokiran do provjere.", "error")
                    return None
                filled_qty, fill = abs(after - before), None
            else:
                self.store.update_order(cid, res.order.status, res.order.order_id, res.order.raw)
                filled_qty, fill = res.order.executed_qty, res.order.avg_price
            if filled_qty <= 0:
                self.live.set_intent(intent_id, "failed", why=f"status {res.order.status if res.order else '?'}")
                return None
            if not fill:
                pos = next((p for p in await self.f.positions() if p.symbol == symbol), None)
                fill = pos.entry_price if pos else D(0)
            self.live.set_intent(intent_id, "filled", fill=str(fill), qty=str(filled_qty))
            fill_f = float(fill)
            stop = float(round_price(stop_fn(fill_f), info.tick_size, "down" if side > 0 else "up"))
            mp = ManagedPosition(strategy, symbol, side, fill_f, now_ms(), float(filled_qty), stop,
                                 cost_fn(fill_f, stop), signal_time=signal_ms)
            lp = LivePosition(mp, rules=dataclasses.asdict(rules))
            lp.pid = self.live.open_position(strategy, symbol, side, lp.state())
            self.store.open_owned_position("futures", symbol, strategy)
            ok = await self._place_stop(lp, stop, first=True)
            if not ok:
                return None
            if target_r or target_price is not None:
                tgt = target_price if target_price is not None else fill_f + side * target_r * abs(fill_f - stop)
                frac = 1.0 if target_price is not None else target_fraction
                await self.set_take_profit(lp, tgt, frac)
            self.live.save_position(lp.pid, lp.state())
            await self.notify.send(f"ULAZ {strategy} {symbol} {'LONG' if side > 0 else 'SHORT'} {filled_qty} @ {fill}"
                                   f", stop {stop}", "trade")
            return lp

    # ---- stops --------------------------------------------------------------------------
    async def _place_stop(self, lp: LivePosition, price: float, first: bool = False) -> bool:
        """Place a stop for the CURRENT exchange position size. On failure the position is closed."""
        mp = lp.mp
        lp.stop_version += 1
        cid = make_client_id(BOT_PREFIX, mp.strategy, mp.symbol, mp.signal_time, "sl", lp.stop_version)
        qty = abs(await self._position_qty(mp.symbol))
        if qty == 0:
            await self.finalize_flat(lp, "flat_before_stop")
            return False
        try:
            self.store.record_order(cid, market="futures", symbol=mp.symbol, strategy=mp.strategy, purpose="stop",
                                    side=Side.SELL.value if mp.side > 0 else Side.BUY.value, type="STOP_MARKET",
                                    qty=qty, price=price, is_algo=True)
            self._count_order()           # protective orders are never blocked by the brake
            a = await asyncio.wait_for(self.f.place_stop_market(
                mp.symbol, Side.SELL if mp.side > 0 else Side.BUY, qty, D(str(price)), cid,
                working_type=self.working_type, price_protect=self.price_protect), self.timeout)
            if a.status not in ("NEW", "TRIGGERING"):
                raise ExchangeError(f"stop status {a.status}")
            self.store.update_order(cid, a.status, a.algo_id)
        except ReduceOnlyRejected:
            if not first:
                raise                     # caller switches to cancel-then-place
            await self.notify.send(f"{mp.symbol}: stop odbijen (-2022) – pozicija se zatvara.", "error")
            await self.exit_position(lp, "stop_not_confirmed")
            return False
        except (OrderWouldImmediatelyTrigger, Throttled, UnknownExecutionStatus, asyncio.TimeoutError,
                ExchangeError) as e:
            log.error("%s stop %s failed: %s -> closing position", mp.symbol, cid, e)
            await self.notify.send(f"{mp.symbol}: stop nije potvrđen ({type(e).__name__}) – pozicija se zatvara.",
                                   "error")
            await self.exit_position(lp, "stop_not_confirmed")
            return False
        old = lp.stop_cid
        lp.stop_cid = cid
        mp.stop = price
        if old and not first:
            try:
                await self.f.cancel_algo_order(old)
            except OrderNotFound:
                pass
        self.live.save_position(lp.pid, lp.state())
        return True

    async def replace_stop(self, lp: LivePosition, price: float) -> bool:
        info = await self._info(lp.mp.symbol)
        price = float(round_price(price, info.tick_size, "down" if lp.mp.side > 0 else "up"))
        if price == lp.mp.stop:
            return True
        async with self.lock(lp.mp.symbol):
            try:
                return await self._place_stop(lp, price)
            except ReduceOnlyRejected:
                pass
            # Binance refused a second reduceOnly stop: cancel first, then place
            try:
                if lp.stop_cid:
                    await self.f.cancel_algo_order(lp.stop_cid)
            except OrderNotFound:
                pass
            lp.stop_cid = ""
            return await self._place_stop(lp, price, first=True)

    async def set_take_profit(self, lp: LivePosition, price: float, fraction: float) -> None:
        mp = lp.mp
        info = await self._info(mp.symbol)
        pos_qty = abs(await self._position_qty(mp.symbol))
        q = pos_qty if fraction >= 1 else min(pos_qty, round_qty_down(D(str(mp.initial_qty * fraction)),
                                                                     info.step_size))
        if q <= 0:
            return
        px = round_price(price, info.tick_size, "up" if mp.side > 0 else "down")
        if lp.tp_cid:
            try:
                await self.f.cancel_order(mp.symbol, lp.tp_cid)
            except ExchangeError:
                pass
        lp.tp_version += 1
        cid = make_client_id(BOT_PREFIX, mp.strategy, mp.symbol, mp.signal_time, "tp", lp.tp_version)
        self.store.record_order(cid, market="futures", symbol=mp.symbol, strategy=mp.strategy, purpose="tp",
                                side=Side.SELL.value if mp.side > 0 else Side.BUY.value, type="LIMIT", qty=q, price=px)
        self._count_order()
        try:
            if self.tp_mode == "algo":
                await self.f.place_take_profit_market(mp.symbol, Side.SELL if mp.side > 0 else Side.BUY, q, px, cid,
                                                      working_type=self.working_type)
            else:
                await self.f.place_order(mp.symbol, Side.SELL if mp.side > 0 else Side.BUY, "LIMIT", q, cid,
                                         price=px, reduce_only=True, time_in_force="GTX")
            lp.tp_cid = cid
            mp.target, mp.target_fraction = float(px), fraction
        except ExchangeError as e:
            log.warning("%s take profit not placed: %s (trailing stop still protects)", mp.symbol, e)
        self.live.save_position(lp.pid, lp.state())

    # ---- exits --------------------------------------------------------------------------
    async def exit_position(self, lp: LivePosition, reason: str) -> None:
        mp = lp.mp
        qty = await self._position_qty(mp.symbol)
        if qty != 0:
            cid = make_client_id(BOT_PREFIX, mp.strategy, mp.symbol, mp.signal_time, "x", now_ms() % 10 ** 9)
            self.store.record_order(cid, market="futures", symbol=mp.symbol, strategy=mp.strategy, purpose="exit",
                                    side=Side.SELL.value if qty > 0 else Side.BUY.value, type="MARKET", qty=abs(qty))
            self._count_order()
            try:
                res = await self.f.place_order(mp.symbol, Side.SELL if qty > 0 else Side.BUY, "MARKET", abs(qty), cid,
                                               reduce_only=True)
                if res.order:
                    self.store.update_order(cid, res.order.status, res.order.order_id)
            except ReduceOnlyRejected:
                log.info("%s exit: -2022, position probably closed already -> reconcile", mp.symbol)
        await self.finalize_flat(lp, reason)

    async def finalize_flat(self, lp: LivePosition, reason: str, exit_price: Optional[float] = None) -> bool:
        """When the exchange shows 0: cancel all remaining orders, verify, record the trade."""
        mp = lp.mp
        if await self._position_qty(mp.symbol) != 0:
            return False
        await self.f.cancel_everything(mp.symbol)
        left = len(await self.f.open_orders(mp.symbol)) + len(await self.f.open_algo_orders(mp.symbol))
        if left:
            self.blocked[mp.symbol] = "orders left after flat"
            await self.notify.send(f"{mp.symbol}: nakon zatvaranja ostali su nalozi ({left}) – simbol blokiran.",
                                   "error")
        px = exit_price if exit_price is not None else await self._exit_price_estimate(mp)
        exact = await self._realized_from_exchange(mp)
        if exact is not None:
            net, fees, funding, px = exact
            mp.fees, mp.funding = fees, funding
        else:
            net = (px - mp.entry_price) * mp.side * mp.qty + mp.realized - mp.fees - mp.funding
        r = net / mp.initial_risk_cash if mp.initial_risk_cash > 0 else 0.0
        self.live.add_trade(strategy=mp.strategy, symbol=mp.symbol, side=mp.side, entry_ms=mp.entry_time,
                            exit_ms=now_ms(), entry_price=mp.entry_price, exit_price=px, qty=mp.initial_qty,
                            initial_risk=mp.initial_risk_cash, pnl_net=net, r=r, fees=mp.fees, funding=mp.funding,
                            reason=reason, mode=self.mode)
        self.live.close_position(lp.pid)
        self.store.close_owned_position("futures", mp.symbol)
        if self.on_trade is not None:
            self.on_trade(mp.strategy, net)
        await self.notify.send(f"IZLAZ {mp.strategy} {mp.symbol} ({reason}) @ {px:.6g}, R {r:+.2f}", "trade")
        return True

    async def _realized_from_exchange(self, mp: ManagedPosition) -> Optional[tuple[float, float, float, float]]:
        """(net pnl, fees, funding paid, avg exit price) from the account's own trades and income."""
        try:
            fills = await self.f.user_trades(mp.symbol, mp.entry_time - 60_000)
            inc = await self.f.income(mp.entry_time - 60_000, now_ms(), income_type="FUNDING_FEE", symbol=mp.symbol)
        except Exception as e:
            log.warning("%s: realized pnl lookup failed (%s), using estimate", mp.symbol, e)
            return None
        if not fills:
            return None
        realized = sum(float(t.get("realizedPnl", 0)) for t in fills)
        fees = sum(float(t.get("commission", 0)) for t in fills if t.get("commissionAsset") == "USDT")
        funding_received = sum(float(i.get("income", 0)) for i in inc)
        closing = [t for t in fills if (t.get("side") == "SELL") == (mp.side > 0)]
        qty = sum(float(t["qty"]) for t in closing)
        px = sum(float(t["qty"]) * float(t["price"]) for t in closing) / qty if qty else mp.stop
        return realized - fees + funding_received, fees, -funding_received, px

    async def _exit_price_estimate(self, mp: ManagedPosition) -> float:
        try:
            pi = await self.f.premium_index(mp.symbol)
            return float(pi["markPrice"])
        except Exception:
            return mp.stop
