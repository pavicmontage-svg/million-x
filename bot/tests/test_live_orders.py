"""Phase 6 safety tests for the order manager, kill switch and paper executor (spec 12:
races, duplicate entries, stop failures - the bot must never end with an unprotected or
reversed position)."""
import asyncio
from decimal import Decimal

import pytest

from mxbot.exchange.base import (AlgoOrder, Market, Order, OrderResolution, Position, Side, SubmitResult,
                                 SymbolInfo)
from mxbot.exchange.errors import (OrderNotFound, OrderWouldImmediatelyTrigger, ReduceOnlyRejected, Throttled,
                                   UnknownExecutionStatus)
from mxbot.live.kill import kill_all
from mxbot.live.orders import OrderManager
from mxbot.live.paper import PaperExecutor
from mxbot.monitoring.notify import ConsoleNotifier
from mxbot.risk import CostModel
from mxbot.storage import Store
from mxbot.storage.db import LiveState
from mxbot.strategies.exits import ExitRules

D = Decimal
INFO = SymbolInfo("BTCUSDT", Market.FUTURES, "BTC", "USDT", "TRADING", D("0.1"), D("0.001"), D("0.001"), D("1000"),
                  D("0.001"), D("0.001"), D("120"), D("100"), "PERPETUAL", "COIN")


class FakeFutures:
    def __init__(self):
        self.pos: dict[str, Decimal] = {}
        self.algos: dict[str, AlgoOrder] = {}
        self.orders: dict[str, Order] = {}
        self.mark = D("50000")
        self.stop_errors: list[Exception] = []
        self.second_stop_rejected = False
        self.stop_delay = 0.0
        self.entry_lost = False
        self.calls: list[str] = []

    async def symbols(self, refresh=False):
        return {"BTCUSDT": INFO}

    async def position_amount(self, symbol):
        return self.pos.get(symbol, D(0))

    async def positions(self):
        return [Position(s, a, self.mark, self.mark, D("30000"), D(0), D(0)) for s, a in self.pos.items() if a]

    async def place_order(self, symbol, side, type, quantity, client_id, *, price=None, reduce_only=False,
                          time_in_force=None):
        self.calls.append(f"order {type} {side.value} {quantity} ro={reduce_only}")
        cur = self.pos.get(symbol, D(0))
        sign = 1 if side is Side.BUY else -1
        if type == "LIMIT":
            o = Order(symbol, Market.FUTURES, "1", client_id, side, "LIMIT", "NEW", quantity, D(0), D(0), price or D(0),
                      reduce_only)
            self.orders[client_id] = o
            return SubmitResult(OrderResolution.PLACED, o)
        if reduce_only and (cur == 0 or (cur > 0) == (sign > 0) or quantity > abs(cur)):
            raise ReduceOnlyRejected("ReduceOnly Order is rejected.", code=-2022)
        self.pos[symbol] = cur + sign * quantity
        if self.entry_lost and not reduce_only:
            return SubmitResult(OrderResolution.UNRESOLVED, None, "timeout")
        return SubmitResult(OrderResolution.PLACED, Order(symbol, Market.FUTURES, "1", client_id, side, "MARKET",
                                                          "FILLED", quantity, quantity, self.mark))

    async def place_stop_market(self, symbol, side, quantity, trigger_price, client_algo_id, *,
                                working_type="MARK_PRICE", price_protect=False, reduce_only=True):
        self.calls.append(f"stop {trigger_price} {quantity}")
        if self.stop_delay:
            await asyncio.sleep(self.stop_delay)
        if self.stop_errors:
            raise self.stop_errors.pop(0)
        active = [a for a in self.algos.values() if a.symbol == symbol and a.status == "NEW"]
        if self.second_stop_rejected and active:
            raise ReduceOnlyRejected("ReduceOnly Order is rejected.", code=-2022)
        a = AlgoOrder(symbol, str(len(self.algos)), client_algo_id, side, "STOP_MARKET", "NEW", trigger_price,
                      quantity, True, False, working_type)
        self.algos[client_algo_id] = a
        return a

    async def cancel_algo_order(self, cid):
        a = self.algos.get(cid)
        if a is None or a.status != "NEW":
            raise OrderNotFound("unknown")
        self.algos[cid] = AlgoOrder(**{**a.__dict__, "status": "CANCELED"})

    async def open_algo_orders(self, symbol=None):
        return [a for a in self.algos.values() if a.status == "NEW" and (symbol is None or a.symbol == symbol)]

    async def open_orders(self, symbol=None):
        return [o for o in self.orders.values() if o.status == "NEW" and (symbol is None or o.symbol == symbol)]

    async def cancel_order(self, symbol, cid):
        o = self.orders.pop(cid, None)
        if o is None:
            raise OrderNotFound("unknown")

    async def cancel_everything(self, symbol):
        for cid, a in list(self.algos.items()):
            if a.symbol == symbol and a.status == "NEW":
                self.algos[cid] = AlgoOrder(**{**a.__dict__, "status": "CANCELED"})
        for cid in [c for c, o in self.orders.items() if o.symbol == symbol]:
            del self.orders[cid]

    async def premium_index(self, symbol=None):
        return {"markPrice": str(self.mark)}

    async def user_trades(self, symbol, start_ms=None, limit=1000):
        return []

    async def income(self, *a, **k):
        return []

    def trigger_stop(self, symbol):
        """Simulate the exchange executing our stop."""
        for cid, a in self.algos.items():
            if a.symbol == symbol and a.status == "NEW":
                self.algos[cid] = AlgoOrder(**{**a.__dict__, "status": "FINISHED"})
                self.pos[symbol] = D(0)
                return


def _om(tmp_path, f=None, timeout=10.0):
    f = f or FakeFutures()
    return OrderManager(f, Store(tmp_path / "s.sqlite"), ConsoleNotifier(), stop_confirm_timeout_s=timeout), f


async def _enter(om, signal_ms=1):
    cm = CostModel(0.0005, 0.0002, 0.0002)
    return await om.open_position(strategy="A", symbol="BTCUSDT", side=1, qty=0.0123, signal_ms=signal_ms,
                                  stop_fn=lambda fill: fill - 1000, rules=ExitRules(), target_r=2.0,
                                  target_fraction=0.33, target_price=None,
                                  cost_fn=lambda fill, st: cm.trade_costs_per_unit(fill, st))


async def test_entry_places_reduce_only_stop_with_exchange_quantity(tmp_path):
    om, f = _om(tmp_path)
    lp = await _enter(om)
    assert f.pos["BTCUSDT"] == D("0.012")                      # rounded down to the step
    stops = await f.open_algo_orders("BTCUSDT")
    assert len(stops) == 1 and stops[0].quantity == D("0.012") and stops[0].trigger_price == D("49000")
    assert lp.mp.target == pytest.approx(52000) and list(f.orders.values())[0].reduce_only
    assert ("futures", "BTCUSDT") in om.store.owned_open_positions()


async def test_duplicate_signal_never_enters_twice(tmp_path):
    om, f = _om(tmp_path)
    await _enter(om, signal_ms=42)
    assert await _enter(om, signal_ms=42) is None
    assert f.pos["BTCUSDT"] == D("0.012")


@pytest.mark.parametrize("err", [OrderWouldImmediatelyTrigger("would trigger", code=-2021),
                                 Throttled("overloaded", code=-1008), UnknownExecutionStatus("lost")])
async def test_stop_failure_closes_position(tmp_path, err):
    om, f = _om(tmp_path)
    f.stop_errors = [err]
    assert await _enter(om) is None
    assert f.pos["BTCUSDT"] == 0 and not await f.open_algo_orders("BTCUSDT")
    tr = LiveState(om.store).trades()
    assert tr[-1]["reason"] == "stop_not_confirmed"


async def test_stop_not_confirmed_in_10s_closes(tmp_path):
    om, f = _om(tmp_path, timeout=0.05)
    f.stop_delay = 0.5
    assert await _enter(om) is None and f.pos["BTCUSDT"] == 0


async def test_replace_stop_place_then_cancel(tmp_path):
    om, f = _om(tmp_path)
    lp = await _enter(om)
    old = lp.stop_cid
    assert await om.replace_stop(lp, 50100.04)
    active = await f.open_algo_orders("BTCUSDT")
    assert len(active) == 1 and active[0].trigger_price == D("50100") and active[0].client_algo_id != old
    assert f.calls.index(f"stop 50100.0 0.012") >= 0


async def test_replace_stop_cancel_then_place_when_second_stop_rejected(tmp_path):
    om, f = _om(tmp_path)
    lp = await _enter(om)
    f.second_stop_rejected = True
    assert await om.replace_stop(lp, 50100)
    active = await f.open_algo_orders("BTCUSDT")
    assert len(active) == 1 and active[0].trigger_price == D("50100") and f.pos["BTCUSDT"] == D("0.012")


async def test_time_stop_exit_racing_a_triggered_stop_never_reverses(tmp_path):
    om, f = _om(tmp_path)
    lp = await _enter(om)
    f.trigger_stop("BTCUSDT")                 # exchange closed the position a moment ago
    await om.exit_position(lp, "time_stop")   # our late exit: reduceOnly, qty from the exchange
    assert f.pos["BTCUSDT"] == 0
    assert not any("ro=False" in c and "SELL" in c for c in f.calls)


async def test_exit_with_stale_local_qty_uses_exchange_qty(tmp_path):
    om, f = _om(tmp_path)
    lp = await _enter(om)
    f.pos["BTCUSDT"] = D("0.008")             # take profit filled partially
    lp.mp.qty = 0.012                         # local state still old
    await om.exit_position(lp, "signal")
    assert f.pos["BTCUSDT"] == 0 and "order MARKET SELL 0.008 ro=True" in f.calls


async def test_lost_entry_response_resolved_from_position(tmp_path):
    om, f = _om(tmp_path)
    f.entry_lost = True
    lp = await _enter(om)
    assert lp is not None and lp.mp.qty == pytest.approx(0.012) and len(await f.open_algo_orders("BTCUSDT")) == 1


async def test_kill_switch_cancels_everything_and_flattens(tmp_path):
    om, f = _om(tmp_path)
    await _enter(om)
    store = om.store
    rep = await kill_all(f, store, ConsoleNotifier(), "test")
    assert rep["clean"] and f.pos["BTCUSDT"] == 0 and not await f.open_algo_orders() and not await f.open_orders()
    assert store.get_meta("killed") == "test"


async def test_paper_executor_stop_first_then_target(tmp_path):
    store = Store(tmp_path / "p.sqlite")
    cm = CostModel(0.0005, 0.0002, 0.0)
    pe = PaperExecutor(store, ConsoleNotifier(), {"BTCUSDT": cm}, 10_000)
    closed = []
    pe.on_trade = lambda s, pnl: closed.append(pnl)
    pe.marks["BTCUSDT"] = 100.0
    lp = await pe.open_position(strategy="A", symbol="BTCUSDT", side=1, qty=10, signal_ms=1,
                                stop_fn=lambda fill: fill - 2, rules=ExitRules(), target_r=2.0, target_fraction=0.5,
                                target_price=None, cost_fn=lambda a, b: 0.0)
    await pe.on_mark("BTCUSDT", 104.5, [lp])               # partial TP at 104
    assert lp.mp.partial_done and lp.mp.qty == pytest.approx(5)
    await pe.on_mark("BTCUSDT", 97.9, [lp])                # stop at 98
    assert lp.mp.qty == 0 and len(closed) == 1
    t = LiveState(store).trades()[-1]
    assert t["mode"] == "paper" and t["reason"] == "stop"


async def test_order_rate_brake_blocks_entries_not_stops(tmp_path):
    om, f = _om(tmp_path)
    om.max_orders_per_minute = 2
    lp = await _enter(om, signal_ms=1)          # entry + stop (+ tp) = 3 orders -> brake on
    assert lp is not None and om.entries_braked()
    assert await _enter(om, signal_ms=2) is None                  # new entry refused
    assert await om.replace_stop(lp, 49500)                       # protective order still allowed


async def test_reconcile_restores_missing_stop_and_records_exchange_close(tmp_path):
    from mxbot.config import Secrets, load_settings
    from mxbot.live.runtime import BotRuntime
    from mxbot.risk import GovernorConfig, RiskGovernor
    s = load_settings(overrides={"general": {"data_dir": str(tmp_path)},
                                 "strategy_a": {"enabled": True, "symbols": ["BTCUSDT"]}})
    om, f = _om(tmp_path)
    lp = await _enter(om)
    # simulate a restart: a new runtime loads the position from SQLite
    rt = BotRuntime(s, Secrets(), "demo", notifier=ConsoleNotifier())
    rt.f, rt.store, rt.live, rt.exec = f, om.store, LiveState(om.store), om
    rt.gov = RiskGovernor(GovernorConfig(), 10_000, 0)
    om.on_trade = rt._on_trade_closed
    for row in rt.live.open_positions():
        from mxbot.live.orders import LivePosition
        rt.positions[row["symbol"]] = LivePosition.from_state(row["id"], row["state"])
    # the stop disappeared while the bot was down
    await f.cancel_algo_order(lp.stop_cid)
    assert not await f.open_algo_orders("BTCUSDT")
    await rt.reconcile_all()
    stops = await f.open_algo_orders("BTCUSDT")
    assert len(stops) == 1 and stops[0].quantity == D("0.012")
    # the exchange then closes the position via the stop -> reconcile records the trade
    f.trigger_stop("BTCUSDT")
    await rt.reconcile_symbol("BTCUSDT")
    assert "BTCUSDT" not in rt.positions and rt.live.trades()[-1]["reason"] == "closed_on_exchange"
    assert not rt.live.open_positions()


async def test_reconcile_flags_foreign_position(tmp_path):
    from mxbot.config import Secrets, load_settings
    from mxbot.live.runtime import BotRuntime
    s = load_settings(overrides={"general": {"data_dir": str(tmp_path)},
                                 "strategy_a": {"enabled": True, "symbols": ["BTCUSDT"]}})
    om, f = _om(tmp_path)
    f.pos["ETHUSDT"] = D("1")                     # opened by someone else
    rt = BotRuntime(s, Secrets(), "demo", notifier=ConsoleNotifier())
    rt.f, rt.store, rt.live, rt.exec = f, om.store, LiveState(om.store), om
    await rt.reconcile_all()
    assert rt.blocked_reason and "ETHUSDT" in rt.blocked_reason
