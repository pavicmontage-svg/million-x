"""Live runtime for `mxbot paper` and `mxbot demo` (spec 6, 7, 9, 11).

Only strategies with `enabled: true` trade. In Phase 6 that is strategy A (it passed
the validation); C and B failed and stay disabled - the runtime refuses to start if
they are enabled without a live implementation being approved.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from ..config import Secrets, Settings
from ..exchange.binance import BinanceClients, make_clients
from ..exchange.binance.futures import BinanceFutures
from ..exchange.binance.http import BinanceHttp
from ..exchange.binance.ws import FUTURES_USER_EVENTS, WsConnection, futures_market_url, futures_private_url, unwrap
from ..exchange.errors import ExchangeError
from ..exchange.filters import D
from ..monitoring.notify import make_notifier
from ..risk import (GovernorConfig, OpenRisk, PortfolioLimits, RiskGovernor, check_portfolio, cost_model_for,
                    funding_paid_apr, liquidation_ok, open_risk_cash, position_size, sizing_capital)
from ..risk.rules import CostModel
from ..runtime.clock import DAY_MS, fmt_dual, now_ms
from ..runtime.lock import InstanceLock
from ..runtime.preflight import startup_gate
from ..storage import Store
from ..storage.db import LiveState
from ..strategies import trend_a
from ..strategies.exits import on_bar_close, on_funding
from .kill import KILLED_KEY, kill_all
from .market import BarBuffer, backfill
from .orders import LivePosition, OrderManager
from .paper import PaperExecutor

log = logging.getLogger("mxbot.runtime")
HISTORY_BARS_4H = 2600          # 365 days for the ATR percentile + EMA200/ADX warm-up


def depth_slippage_bps(book: dict[str, Any], side: int, qty: float) -> float:
    """Average fill vs mid for a market order of `qty` walking the order book."""
    levels = book.get("asks" if side > 0 else "bids") or []
    bids, asks = book.get("bids") or [], book.get("asks") or []
    if not levels or not bids or not asks:
        return float("inf")
    mid = (float(bids[0][0]) + float(asks[0][0])) / 2
    left, cost = qty, 0.0
    for px, q in levels:
        take = min(left, float(q))
        cost += take * float(px)
        left -= take
        if left <= 1e-12:
            break
    if left > 1e-12:
        return float("inf")
    avg = cost / qty
    return abs(avg - mid) / mid * 10_000


class BotRuntime:
    def __init__(self, settings: Settings, secrets: Secrets, mode: str, *, notifier: Any = None,
                 clients: Optional[BinanceClients] = None, market_data: Optional[BinanceFutures] = None):
        if mode not in ("paper", "demo"):
            raise ValueError("mode must be paper or demo (live is locked until Phase 7)")
        if settings.strategy_b.enabled or settings.strategy_c.enabled:
            raise RuntimeError("strategies B/C are enabled in the config, but they failed the validation and have "
                               "no approved live implementation - disable them")
        self.s, self.secrets, self.mode = settings, secrets, mode
        self.notify = notifier or make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token,
                                                secrets.telegram_chat_id)
        self.symbols = list(settings.strategy_a.symbols) if settings.strategy_a.enabled else []
        self.params = trend_a.AParams.from_settings(settings)
        self.clients = clients
        self._md_override = market_data
        self.watchdog_interval_s = 15.0
        self.buffers = {s: BarBuffer(s, "4h") for s in self.symbols}
        self.marks: dict[str, float] = {}
        self.positions: dict[str, LivePosition] = {}
        self.data_ok = False
        self.user_stream_ok = mode == "paper"
        self.stop_flag = asyncio.Event()
        self.blocked_reason: Optional[str] = None
        self.costs: dict[str, CostModel] = {}
        self.last_funding_seen: dict[str, int] = {}
        self.ws: list[WsConnection] = []
        self.watch: dict[str, dict[str, Any]] = {}
        self.market_data_source = ""
        self.started_ms = now_ms()
        data = Path(settings.general.data_dir)
        self.status_path = data / f"status-{mode}.json"
        self.heartbeat_path = data / f"heartbeat-{mode}"
        self.kill_flag = data / "KILL"
        self.stop_file = data / f"STOP-{mode}"

    # ---- setup -----------------------------------------------------------------------------
    async def _setup(self) -> None:
        g = self.s.general
        db = g.db_path if self.mode == "demo" else str(Path(g.data_dir) / "paper.sqlite")
        self.store = Store(db)
        self.live = LiveState(self.store)
        if self.store.get_meta(KILLED_KEY):
            raise RuntimeError(f"bot was stopped by the kill switch ({self.store.get_meta(KILLED_KEY)}); "
                               "start again only with `mxbot restart --reset-peak`")
        if self.clients is None:
            self.clients = make_clients(self.s, self.secrets)
        self.f: BinanceFutures = self.clients.futures
        # paper runs on LIVE public market data (no keys needed); demo on the demo endpoints
        self.market_data_source = "demo"
        if self.mode == "paper":
            self.md = self._md_override or BinanceFutures(BinanceHttp(self.s.exchange.live.futures_rest, timeout_s=15))
            self.ws_base = self.s.exchange.live.futures_ws
            self.market_data_source = "live (javni podaci)"
            try:
                await self.md.sync_time()
            except ExchangeError as e:
                # e.g. HTTP 451 at a restricted location: paper continues on DEMO market data
                log.warning("live public market data unavailable (%s): using demo market data", e)
                await self.md.aclose()
                self.md = self.f
                self.ws_base = self.s.exchange.demo.futures_ws
                self.market_data_source = f"demo (live nedostupan: {e.http_status or type(e).__name__})"
        else:
            self.md = self.f
            self.ws_base = self.s.endpoints().futures_ws
        await self.md.sync_time()
        syms = await self.md.symbols(refresh=True)
        for s in self.symbols:
            if s not in syms:
                raise RuntimeError(f"{s} not on the exchange")
            self.costs[s] = cost_model_for(s, self.s.costs, self.s.execution.major_symbols)
        if self.mode == "demo":
            await self.f.sync_time()
            for s in self.symbols:                      # real commission rates (spec 5)
                try:
                    cr = await self.f.commission_rate(s)
                    c = self.costs[s]
                    self.costs[s] = CostModel(float(cr.taker), float(cr.maker), c.slippage, c.stop_slippage_mult)
                except ExchangeError as e:
                    log.warning("commission rate %s: %s (using config)", s, e)
            fa = await startup_gate(self.f, self.clients.spot, self.store, self.notify)
            if not fa.clean:
                self.blocked_reason = "foreign positions/orders on the account"
            self.exec = OrderManager(self.f, self.store, self.notify, mode="demo",
                                     stop_confirm_timeout_s=self.s.risk.stop_confirm_timeout_s,
                                     working_type=self.s.execution.stop_working_type,
                                     price_protect=self.s.execution.stop_price_protect,
                                     take_profit_mode=self.s.execution.take_profit_mode)
            if await self.f.dual_side_position():
                self.blocked_reason = "account is in hedge mode (one-way required)"
            if await self.f.multi_assets_mode():
                self.blocked_reason = "multi-assets mode is on (single-asset required)"
            equity = await self._account_equity()
        else:
            equity = float(self.live.get_json("paper_cash", 10_000.0))
            self.exec = PaperExecutor(self.store, self.notify, self.costs, equity)
        self.exec.on_trade = self._on_trade_closed
        if hasattr(self.exec, "max_orders_per_minute"):
            self.exec.max_orders_per_minute = self.s.risk.brakes.max_orders_per_minute
        for row in self.live.open_positions():
            self.positions[row["symbol"]] = LivePosition.from_state(row["id"], row["state"])
        gstate = self.live.get_json("governor")
        self.gov = RiskGovernor(GovernorConfig.from_settings(self.s), equity, now_ms())
        if gstate:
            for k in ("peak", "day", "day_start_equity", "daily_blocked", "half_risk", "restart_half_until",
                      "loss_streak", "paused_until", "fees_today", "fee_blocked"):
                if k in gstate:
                    setattr(self.gov, k, gstate[k])
        for cf in self.live.take_unapplied_cashflows():
            self.gov.cashflow(float(cf["amount"]))
            log.info("cash flow applied: %s (%s)", cf["amount"], cf["note"])
        for s in self.symbols:
            n = await backfill(self.md, self.buffers[s], HISTORY_BARS_4H)
            log.info("%s: %d bars of 4h history, gaps %d", s, n, self.buffers[s].gaps())
            self._update_watch(s)

    def _on_trade_closed(self, strategy: str, pnl: float) -> None:
        for ev in self.gov.on_trade_closed(strategy, pnl, now_ms()):
            asyncio.ensure_future(self.notify.send(f"Pauza strategije: {ev.detail} – 24 h bez novih ulaza.", "warning"))

    async def _account_equity(self) -> float:
        acc = await self.f.account()
        tot = acc.get("totalMarginBalance")
        if tot is not None:
            return float(tot)
        usdt = next((b for b in await self.f.balances() if b.asset == "USDT"), None)
        return float(usdt.margin_balance) if usdt else 0.0

    async def equity(self) -> float:
        if self.mode == "paper":
            return self.exec.equity(list(self.positions.values()))
        return await self._account_equity()

    # ---- streams --------------------------------------------------------------------------
    def _start_streams(self) -> None:
        streams = []
        for s in self.symbols:
            streams += [f"{s.lower()}@kline_4h", f"{s.lower()}@markPrice@1s"]
        if streams:
            self.ws.append(WsConnection(futures_market_url(self.ws_base, streams), self._on_market, name="market"))
        if self.mode == "demo":
            async def url() -> str:
                lk = await self.f.create_listen_key()
                return futures_private_url(self.ws_base, lk, FUTURES_USER_EVENTS)
            self.ws.append(WsConnection(url, self._on_user, name="user"))

    async def _on_market(self, msg: dict[str, Any]) -> None:
        d = unwrap(msg)
        e = d.get("e")
        if e == "markPriceUpdate":
            sym, px = d["s"], float(d["p"])
            self.marks[sym] = px
            if self.mode == "paper":
                self.exec.marks[sym] = px            # the simulator fills entries at the live mark price
                if sym in self.positions:
                    await self.exec.on_mark(sym, px, [self.positions[sym]])
                    if self.positions[sym].mp.qty <= 0:
                        self.positions.pop(sym, None)
        elif e == "kline":
            k = d["k"]
            if k.get("x"):
                sym = d["s"]
                buf = self.buffers.get(sym)
                if buf and buf.add(int(k["t"]), float(k["o"]), float(k["h"]), float(k["l"]), float(k["c"]),
                                   float(k["v"])):
                    await self.on_bar_close(sym)

    async def _on_user(self, msg: dict[str, Any]) -> None:
        e = msg.get("e")
        self.user_stream_ok = True
        if e == "ORDER_TRADE_UPDATE":
            o = msg.get("o", {})
            if o.get("x") == "TRADE":
                self.live.add_execution(ts_ms=int(msg.get("T", now_ms())), symbol=o.get("s"), client_id=o.get("c"),
                                        side=o.get("S"), qty=float(o.get("l", 0)), price=float(o.get("L", 0)),
                                        fee=float(o.get("n", 0) or 0), fee_asset=o.get("N"),
                                        realized=float(o.get("rp", 0) or 0), raw=o)
            if o.get("s") in self.positions:
                asyncio.ensure_future(self.reconcile_symbol(o["s"]))
        elif e == "ACCOUNT_UPDATE":
            for p in msg.get("a", {}).get("P", []):
                if p.get("s") in self.positions:
                    asyncio.ensure_future(self.reconcile_symbol(p["s"]))
        elif e in ("ALGO_UPDATE", "CONDITIONAL_ORDER_TRIGGER_REJECT"):
            txt = json.dumps(msg)
            for sym, lp in list(self.positions.items()):
                if lp.stop_cid and lp.stop_cid in txt and any(x in txt for x in ("REJECTED", "EXPIRED", "CANCELED")) \
                        or e == "CONDITIONAL_ORDER_TRIGGER_REJECT" and sym in txt:
                    asyncio.ensure_future(self.reconcile_symbol(sym))

    # ---- bar close: exits first, then signals ---------------------------------------------
    def _update_watch(self, sym: str, f=None) -> None:
        from ..regime import NAMES
        buf = self.buffers[sym]
        if len(buf.c) < 30:
            return
        t, o, h, l, c, v = buf.arrays()
        f = f or trend_a.features(h, l, c, v, self.params)
        last = float(c[-1])
        self.watch[sym] = {
            "close": last, "bar_open": int(t[-1]), "next_close": int(t[-1]) + 2 * buf.tf,
            "regime": NAMES.get(int(f.regime[-1]), "?"),
            "donchian_high": float(f.don_hi[-1]) if f.don_hi[-1] == f.don_hi[-1] else None,
            "donchian_low": float(f.don_lo[-1]) if f.don_lo[-1] == f.don_lo[-1] else None,
            "to_long_breakout_pct": (float(f.don_hi[-1]) / last - 1) * 100 if f.don_hi[-1] == f.don_hi[-1] else None,
            "to_short_breakout_pct": (1 - float(f.don_lo[-1]) / last) * 100 if f.don_lo[-1] == f.don_lo[-1] else None,
            "volume_ratio": float(v[-1] / f.vol_avg[-1]) if f.vol_avg[-1] == f.vol_avg[-1] and f.vol_avg[-1] else None,
            "atr_percentile": float(f.atr_rank[-1] * 100) if f.atr_rank[-1] == f.atr_rank[-1] else None,
            "mark": self.marks.get(sym),
        }

    async def on_bar_close(self, sym: str) -> None:
        buf = self.buffers[sym]
        t, o, h, l, c, v = buf.arrays()
        f = trend_a.features(h, l, c, v, self.params)
        self._update_watch(sym, f)
        lp = self.positions.get(sym)
        if lp is not None and lp.mp.qty > 0:
            await self._manage(lp, float(h[-1]), float(l[-1]), float(c[-1]), float(f.atr_trail[-1]),
                               float(f.exit_lo[-1]) if f.exit_lo is not None else None,
                               float(f.exit_hi[-1]) if f.exit_hi is not None else None)
        if sym not in self.positions:
            await self._maybe_enter(sym, t, h, l, c, v)
        self._save_status()

    async def _manage(self, lp: LivePosition, high: float, low: float, close: float, atr_trail: float,
                      don_lo: Optional[float], don_hi: Optional[float]) -> None:
        mp = lp.mp
        mark = self.marks.get(mp.symbol, close)
        acts = on_bar_close(mp, lp.exit_rules(), high=high, low=low, close=close, mark_close=mark,
                            atr_trail=atr_trail, donchian_level=(don_lo if mp.side > 0 else don_hi))
        for a in acts:
            if a.kind == "exit":
                await self.exec.exit_position(lp, a.reason)
                self.positions.pop(mp.symbol, None)
                return
            if a.kind == "set_stop":
                await self.exec.replace_stop(lp, a.price)
                await self.notify.send(f"Pomak stopa {mp.strategy} {mp.symbol} → {a.price:.6g}", "info")
        self.live.save_position(lp.pid, lp.state())

    def _entry_block(self, sym: str, ts: int) -> Optional[str]:
        if self.blocked_reason:
            return self.blocked_reason
        if not self.data_ok:
            return "market data not fresh"
        if not self.user_stream_ok:
            return "user data stream not confirmed"
        if self.mode == "demo" and sym in self.exec.blocked:
            return self.exec.blocked[sym]
        if self.mode == "demo" and self.exec.entries_braked():
            return "order rate brake"
        for w in self.s.maintenance_windows:
            st, en = int(w.start_utc.timestamp() * 1000), int(w.end_utc.timestamp() * 1000)
            if st - 3_600_000 <= ts <= en:
                return f"maintenance {w.note}"
        return self.gov.entry_block_reason("A", sym, ts)

    async def _maybe_enter(self, sym: str, t, h, l, c, v) -> None:
        sig, _ = trend_a.signals(sym, h, l, c, v, self.params)
        s = (sig.get(len(c) - 1) or [None])[0]
        if s is None:
            return
        ts = int(t[-1]) + self.buffers[sym].tf
        why = self._entry_block(sym, ts)
        cm = self.costs[sym]
        price = self.marks.get(sym, float(c[-1]))
        stop = s.stop_for(price)
        if why is None and cm.trade_costs_per_unit(price, stop) / abs(price - stop) > s.max_cost_fraction:
            why = "cost_filter"
        if why is None:
            try:
                pi = await self.md.premium_index(sym)
                hist = await self.md.funding_rate_history(sym, limit=3)
                iv = max((int(hist[-1]["fundingTime"]) - int(hist[-2]["fundingTime"])) / 3_600_000, 1.0) \
                    if len(hist) >= 2 else 8.0
                if funding_paid_apr(s.side, float(pi["lastFundingRate"]), iv) > self.s.execution.funding_entry_max_apr_pct:
                    why = "funding_filter"
            except (ExchangeError, KeyError, ValueError) as e:
                why = f"funding data unavailable ({e})"
        equity = await self.equity() if why is None else 0.0
        cap = sizing_capital(equity, self.s.general.capital_cap_usdt)
        qty = position_size(cap, s.risk_pct, price, stop, risk_multiplier=self.gov.risk_multiplier()) if why is None else 0
        if why is None and qty <= 0:
            why = "size zero"
        if why is None:
            info = (await self.md.symbols())[sym]
            if float(info.min_notional) > qty * price:
                why = "below min notional"
        if why is None:
            lim = self.s.risk
            risks = [OpenRisk(p.mp.strategy, p.mp.symbol, p.mp.side,
                              open_risk_cash(p.mp.side, p.mp.qty, p.mp.entry_price, p.mp.stop, self.costs[p.mp.symbol]),
                              p.mp.qty * p.mp.entry_price) for p in self.positions.values()]
            new = OpenRisk("A", sym, s.side, open_risk_cash(s.side, qty, price, stop, cm), qty * price)
            why = check_portfolio(new, risks, cap, PortfolioLimits(
                lim.correlated_same_direction_risk_pct, lim.total_open_risk_pct, lim.max_effective_leverage,
                lim.fat_finger_max_notional_pct, lim.min_free_margin_pct), leverage=s.leverage,
                used_margin=sum(r.notional / s.leverage for r in risks), margin_balance=equity)
            if why == "fat_finger":
                await self.notify.send(f"{sym}: nalog odbijen (fat-finger, nominala {qty * price:.0f} USDT)", "warning")
        if why is None:
            try:
                book = await self.md.depth(sym, 100)
                limit_bps = (self.s.execution.max_entry_slippage_bps_major if sym in self.s.execution.major_symbols
                             else self.s.execution.max_entry_slippage_bps_other)
                if depth_slippage_bps(book, s.side, qty) > limit_bps:
                    why = "liquidity"
            except ExchangeError as e:
                why = f"order book unavailable ({e})"
        self.store.audit("signal", {"strategy": "A", "symbol": sym, "side": s.side, "price": price, "stop": stop,
                                    "qty": qty, "blocked": why, "mode": self.mode}, symbol=sym)
        if why:
            log.info("A %s signal %s not taken: %s", sym, "LONG" if s.side > 0 else "SHORT", why)
            return
        if self.mode == "demo":
            try:
                await self.f.set_isolated(sym)
                await self.f.set_leverage(sym, int(s.leverage))
            except ExchangeError as e:
                log.error("%s margin/leverage setup failed: %s", sym, e)
                return
        lp = await self.exec.open_position(
            strategy="A", symbol=sym, side=s.side, qty=qty, signal_ms=ts, stop_fn=s.stop_for, rules=s.rules,
            target_r=s.target_r, target_fraction=s.rules.partial_tp_fraction, target_price=None,
            cost_fn=lambda fill, st: cm.trade_costs_per_unit(fill, st))
        if lp is None:
            return
        self.positions[sym] = lp
        self.gov.on_entry("A", sym)
        if self.mode == "demo":
            await self._check_liquidation(lp)

    async def _check_liquidation(self, lp: LivePosition) -> None:
        mp = lp.mp
        pos = next((p for p in await self.f.positions() if p.symbol == mp.symbol), None)
        if pos is None:
            return
        if not liquidation_ok(mp.side, mp.entry_price, mp.stop, float(pos.liquidation_price),
                              self.s.risk.liquidation_distance_multiple):
            await self.notify.send(f"{mp.symbol}: likvidacija preblizu stopa – pozicija se zatvara.", "error")
            await self.exec.exit_position(lp, "liquidation_distance")
            self.positions.pop(mp.symbol, None)

    # ---- reconciliation (exchange is the source of truth) ---------------------------------
    async def reconcile_symbol(self, sym: str) -> None:
        if self.mode != "demo" or sym not in self.positions:
            return
        lp = self.positions[sym]
        async with self.exec.lock(sym):
            amt = await self.f.position_amount(sym)
            if amt == 0:
                if await self.exec.finalize_flat(lp, "closed_on_exchange"):
                    self.positions.pop(sym, None)
                return
            if float(abs(amt)) < lp.mp.qty - 1e-12:            # partial take profit filled
                lp.mp.qty = float(abs(amt))
                lp.mp.partial_done = True
                lp.tp_cid = ""
            elif float(abs(amt)) > lp.mp.qty + 1e-9:
                self.exec.blocked[sym] = "position larger than expected"
                await self.notify.send(f"{sym}: pozicija veća od očekivane ({amt}) – nema novih ulaza.", "error")
            algos = {a.client_algo_id: a for a in await self.f.open_algo_orders(sym)}
            stop = algos.get(lp.stop_cid)
            if stop is None or not stop.is_active or D(stop.quantity) != abs(amt):
                log.warning("%s: stop missing/inactive/wrong size -> placing it again", sym)
        if sym in self.positions and (stop is None or not stop.is_active or D(stop.quantity) != abs(amt)):
            lp.stop_cid, old = "", lp.stop_cid
            await self.exec._place_stop(lp, lp.mp.stop, first=True)
            if old and old in algos:
                try:
                    await self.f.cancel_algo_order(old)
                except ExchangeError:
                    pass
        self.live.save_position(lp.pid, lp.state())

    async def reconcile_all(self) -> None:
        if self.mode != "demo":
            return
        try:
            ex_pos = {p.symbol: p for p in await self.f.positions() if p.is_open}
            for sym in list(self.positions):
                await self.reconcile_symbol(sym)
            foreign = [s for s in ex_pos if s not in self.positions]
            if foreign:
                self.blocked_reason = f"positions not opened by the bot: {foreign}"
                await self.notify.send(f"Pozicije koje bot nije otvorio: {foreign} – bot ne otvara nove pozicije.",
                                       "warning")
            owned = self.store.owned_client_ids()
            for o in await self.f.open_orders():
                if o.client_id in owned and o.symbol not in self.positions:
                    await self.f.cancel_order(o.symbol, o.client_id)
            for a in await self.f.open_algo_orders():
                if a.client_algo_id in owned and a.symbol not in self.positions:
                    await self.f.cancel_algo_order(a.client_algo_id)
        except ExchangeError as e:
            log.error("reconcile failed: %s", e)

    # ---- periodic loops -----------------------------------------------------------------------
    async def _loop(self, every_s: float, fn) -> None:
        while not self.stop_flag.is_set():
            try:
                await fn()
            except Exception:
                log.exception("loop %s failed", getattr(fn, "__name__", fn))
            try:
                await asyncio.wait_for(self.stop_flag.wait(), every_s)
            except asyncio.TimeoutError:
                pass

    async def _watchdog(self) -> None:
        now = now_ms()
        streams_ok = True
        market = next((w for w in self.ws if w.name == "market"), None)
        if market is not None:
            for s in self.symbols:
                if market.stats.silent_for(f"{s.lower()}@markPrice@1s") > self.s.risk.data_stale_s or \
                        market.stats.silent_for(f"{s.lower()}@kline_4h") > self.s.risk.data_stale_s:
                    streams_ok = False
        errs = self.f.http.usage.consecutive_errors if self.mode == "demo" else 0
        if errs >= self.s.risk.brakes.max_consecutive_api_errors:
            streams_ok = False
            await self.notify.send(f"{errs} uzastopnih API grešaka – nema novih ulaza.", "warning")
        grace = int(self.s.risk.candle_late_s * 1000)
        late = [s for s, b in self.buffers.items() if not b.is_current(now, grace)]
        filled = []
        for s in late:
            if await backfill(self.md, self.buffers[s], 5):
                log.warning("%s: closed bar was late on the stream, filled from REST", s)
                filled.append(s)
        ok = streams_ok and all(b.is_current(now, grace) for b in self.buffers.values())
        if ok != self.data_ok:
            log.info("data freshness: %s", "OK" if ok else "STALE")
        self.data_ok = ok
        for s in filled:            # data complete again -> the late bar is processed normally
            await self.on_bar_close(s)
        if self.kill_flag.exists():
            await self.kill("KILL flag file")
        if self.stop_file.exists():
            self.stop_file.unlink(missing_ok=True)
            self.stop_flag.set()

    async def _equity_tick(self) -> None:
        eq = await self.equity()
        for ev in self.gov.on_equity(now_ms(), eq):
            await self.notify.send(f"{ev.kind}: {ev.detail}", "critical" if ev.kind == "kill" else "warning")
            if ev.kind == "kill":
                await self.kill("drawdown kill switch")
        st = self.gov.to_dict()
        self.live.set_json("governor", st)
        if self.mode == "paper":
            self.live.set_json("paper_cash", self.exec.cash)

    async def _funding_tick(self) -> None:
        for sym, lp in list(self.positions.items()):
            try:
                hist = await self.md.funding_rate_history(sym, limit=3)
            except ExchangeError:
                continue
            if not hist:
                continue
            last = int(hist[-1]["fundingTime"])
            if last <= self.last_funding_seen.get(sym, lp.mp.entry_time):
                continue
            self.last_funding_seen[sym] = last
            iv = max((last - int(hist[-2]["fundingTime"])) / 3_600_000, 1.0) if len(hist) >= 2 else 8.0
            rate = float(hist[-1]["fundingRate"])
            if self.mode == "paper":
                amt = lp.mp.side * lp.mp.qty * self.marks.get(sym, lp.mp.entry_price) * rate
                lp.mp.funding += amt
                self.exec.cash -= amt
            acts = on_funding(lp.mp, lp.exit_rules(), funding_paid_apr(lp.mp.side, rate, iv))
            if acts:
                await self.exec.exit_position(lp, "funding_exit")
                self.positions.pop(sym, None)

    async def _heartbeat(self) -> None:
        self.heartbeat_path.write_text(str(now_ms()))
        self._save_status()

    def _save_status(self) -> None:
        try:
            st = {"mode": self.mode, "ts": now_ms(), "started": self.started_ms, "data_ok": self.data_ok,
                  "user_stream_ok": self.user_stream_ok, "blocked": self.blocked_reason,
                  "governor": self.gov.to_dict() if hasattr(self, "gov") else None,
                  "positions": [{**lp.state()["mp"], "stop_cid": lp.stop_cid} for lp in self.positions.values()],
                  "last_bars": {s: b.t[-1] if b.t else None for s, b in self.buffers.items()},
                  "marks": self.marks, "watch": self.watch, "market_data": self.market_data_source,
                  "strategies": ["A"] if self.symbols else [], "symbols": self.symbols}
            self.status_path.write_text(json.dumps(st, default=str, indent=1))
        except Exception:
            log.exception("status write failed")

    async def _daily_report(self) -> None:
        now = now_ms()
        h, m = self.s.monitoring.daily_report_utc.hour, self.s.monitoring.daily_report_utc.minute
        due = (now // DAY_MS) * DAY_MS + (h * 60 + m) * 60_000
        last = int(self.store.get_meta(f"daily_report_{self.mode}") or 0)
        if now < due or last >= due:
            return
        self.store.set_meta(f"daily_report_{self.mode}", due)
        trades = [t for t in self.live.trades(due - DAY_MS) if t["mode"] == self.mode]
        by: dict[str, list] = {}
        for t in trades:
            by.setdefault(t["strategy"], []).append(t)
        lines = [f"Dnevni izvještaj ({self.mode}) {fmt_dual(due)}"]
        for k, v in by.items():
            lines.append(f"{k}: {len(v)} tradeova, PnL {sum(x['pnl_net'] for x in v):+.2f} USDT, "
                         f"prosj. R {sum(x['r'] for x in v) / len(v):+.2f}, fee {sum(x['fees'] for x in v):.2f}, "
                         f"funding {sum(x['funding'] for x in v):+.2f}")
        if not trades:
            lines.append("Nema zatvorenih tradeova.")
        for lp in self.positions.values():
            mp = lp.mp
            risk = open_risk_cash(mp.side, mp.qty, mp.entry_price, mp.stop, self.costs[mp.symbol])
            lines.append(f"Otvoreno: {mp.symbol} {'L' if mp.side > 0 else 'S'} {mp.qty:.6g} @ {mp.entry_price:.6g}, "
                         f"stop {mp.stop:.6g}, otvoreni rizik {risk:.2f} USDT")
        all_r = [t["r"] for t in self.live.trades() if t["mode"] == self.mode and t["strategy"] == "A"]
        if all_r:
            lines.append(f"A ukupno {len(all_r)} tradeova, prosj. R {sum(all_r) / len(all_r):+.3f} "
                         f"(backtest OOS: +0.167R)")
        lines.append(f"Kapital {await self.equity():.2f} USDT, DD od vrha {self.gov.drawdown_pct():.2f} %")
        await self.notify.send("\n".join(lines), "info")

    # ---- kill / run ---------------------------------------------------------------------------
    async def kill(self, reason: str) -> None:
        if self.mode == "demo":
            await kill_all(self.f, self.store, self.notify, reason)
        else:
            for lp in list(self.positions.values()):
                await self.exec.exit_position(lp, "kill_switch")
            self.store.set_meta(KILLED_KEY, reason)
        self.positions.clear()
        self.gov.killed = True
        self.stop_flag.set()

    async def run(self) -> None:
        lock = InstanceLock(self.s.general.lock_path if self.mode == "demo"
                            else str(Path(self.s.general.data_dir) / "paper.lock")).acquire()
        try:
            await self._setup()
            self._start_streams()
            tasks = [asyncio.create_task(w.run()) for w in self.ws]
            if self.mode == "demo":
                await self._prove_user_stream()
                await self.reconcile_all()
            await self.notify.send(f"Bot pokrenut ({self.mode}), strategije: {'A' if self.symbols else 'nijedna'}, "
                                   f"simboli: {', '.join(self.symbols) or '-'}"
                                   + (f". BLOKIRANO: {self.blocked_reason}" if self.blocked_reason else ""), "info")
            loops = [self._loop(self.watchdog_interval_s, self._watchdog), self._loop(60, self._equity_tick),
                     self._loop(self.s.monitoring.heartbeat_interval_s, self._heartbeat),
                     self._loop(self.s.risk.reconcile_interval_s, self.reconcile_all),
                     self._loop(300, self._funding_tick), self._loop(60, self._daily_report)]
            if self.mode == "demo":
                loops.append(self._loop(30 * 60, self.f.keepalive_listen_key))
            loop_tasks = [asyncio.create_task(x) for x in loops]
            await self.stop_flag.wait()
            for w in self.ws:
                w.stop()
            for t in tasks + loop_tasks:
                t.cancel()
            await asyncio.gather(*tasks, *loop_tasks, return_exceptions=True)
            self._save_status()
            await self.notify.send(f"Bot zaustavljen ({self.mode}).", "info")
        finally:
            if self.clients:
                await self.clients.aclose()
            lock.release()

    async def _prove_user_stream(self) -> None:
        """No trading until a user-data event really arrived: a leverage set produces
        ACCOUNT_CONFIG_UPDATE (spec 6: kline, markPrice AND user data must arrive first)."""
        user = next(w for w in self.ws if w.name == "user")
        try:
            await asyncio.wait_for(user.connected.wait(), 30)
        except asyncio.TimeoutError:
            await self.notify.send("Korisnički WebSocket se ne spaja – nema trgovanja.", "error")
            return
        for s in self.symbols:
            if s in self.positions:
                continue
            try:
                await self.f.set_leverage(s, int(self.params.leverage))
            except ExchangeError as e:
                log.warning("leverage %s: %s", s, e)
        end = time.time() + 30
        while not self.user_stream_ok and time.time() < end:
            await asyncio.sleep(0.5)
        if not self.user_stream_ok:
            await self.notify.send("Nije stigao nijedan user-data event (ACCOUNT_CONFIG_UPDATE) – nema novih ulaza "
                                   "dok ne stigne.", "warning")
