"""Demo integration test (spec 12 + open questions from Phase 0).

Runs ONLY against Binance Demo endpoints. Read-only checks always run; order tests run
only with `orders=True` and only when the account holds nothing foreign. Every order
test ends in a cleanup that cancels all orders on the test symbol and closes the test
position with a reduceOnly market order.

What it answers for us:
  * connectivity, time offset, rate-limit usage
  * TradFi / whitelist check on the real exchangeInfo
  * account modes (one-way, single-asset), commission rates, positionRisk version
  * routed WebSocket paths on demo (/market, /public, /private) vs legacy URL
  * algo stop placement, ALGO_UPDATE, second reduceOnly stop (-2022?), -4045 limit,
    -2021, what happens to an open stop when the position is closed, -2022 when flat
  * spot WS API user data (userDataStream.subscribe.signature), spot market order,
    universal transfer and /sapi availability on demo
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import Secrets, Settings
from ..exchange.base import Side
from ..exchange.binance import BinanceClients, make_clients
from ..exchange.binance import parse
from ..exchange.binance.ws import (FUTURES_USER_EVENTS, SpotUserDataStream, WsConnection, futures_legacy_url,
                                   futures_market_url, futures_private_url, futures_public_url, unwrap)
from ..exchange.errors import (ExchangeError, MaxStopOrdersExceeded, OrderWouldImmediatelyTrigger,
                               ReduceOnlyRejected)
from ..exchange.filters import round_price, round_qty_down, round_qty_up
from ..exchange.ids import TEST_PREFIX, make_client_id
from ..runtime.preflight import check_account
from ..storage import Store
from .report import Report

log = logging.getLogger("mxbot.integration")
ZERO = Decimal(0)


class Cancelled(Exception):
    pass


@dataclass
class SuiteOptions:
    orders: bool = False              # futures order lifecycle on the demo account
    spot_orders: bool = False         # one small spot market buy + sell
    transfer: bool = False            # 1 USDT spot -> futures -> spot
    apply_settings: bool = False      # switch to one-way / single-asset if flat
    symbol: str = "BTCUSDT"
    spot_symbol: str = "BTCUSDT"
    market_ws_timeout_s: float = 75.0
    stop_probe_max: int = 12
    probe_wait_s: float = 10.0        # listening time for the /public and legacy-URL probes
    settle_s: float = 3.0             # wait after closing a position before checking its stop
    compare_live_exchange_info: bool = True

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class EventLog:
    """User-data events per connection name."""
    events: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    new_event: asyncio.Event = field(default_factory=asyncio.Event)

    def add(self, conn: str, msg: dict[str, Any]) -> None:
        self.events[conn].append(unwrap(msg))
        self.new_event.set()

    def types(self, conn: str) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for e in self.events.get(conn, []):
            out[str(e.get("e", "?"))] += 1
        return dict(out)

    async def wait_for(self, conn: str, pred: Callable[[dict[str, Any]], bool], timeout: float) -> Optional[dict]:
        end = time.monotonic() + timeout
        while True:
            for e in self.events.get(conn, []):
                if pred(e):
                    return e
            left = end - time.monotonic()
            if left <= 0:
                return None
            self.new_event.clear()
            try:
                await asyncio.wait_for(self.new_event.wait(), timeout=left)
            except asyncio.TimeoutError:
                return None


def _contains(ev: dict[str, Any], needle: str) -> bool:
    return needle in json.dumps(ev)


class DemoSuite:
    def __init__(self, settings: Settings, secrets: Secrets, opts: SuiteOptions, *,
                 store: Optional[Store] = None, cancel: Optional[Callable[[], bool]] = None,
                 clients: Optional[BinanceClients] = None):
        self.s = settings
        self.secrets = secrets
        self.o = opts
        self.r = Report(options=opts.to_dict())
        self.ep = settings.endpoints()
        self.cancel = cancel or (lambda: False)
        self.store = store
        self.c = clients
        self.ev = EventLog()
        self._tasks: list[asyncio.Task] = []
        self._conns: list[WsConnection] = []
        self.ts = str(int(time.time()))

    # ---- helpers ------------------------------------------------------------
    def _check_cancel(self) -> None:
        if self.cancel():
            raise Cancelled("zaustavljeno na zahtjev korisnika")

    def cid(self, *parts: Any) -> str:
        return make_client_id(TEST_PREFIX, self.ts, *parts)

    def _bg(self, conn: WsConnection) -> WsConnection:
        self._conns.append(conn)
        self._tasks.append(asyncio.create_task(conn.run()))
        return conn

    async def _stop_bg(self) -> None:
        for c in self._conns:
            c.stop()
        for t in self._tasks:
            try:
                await asyncio.wait_for(t, 5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                t.cancel()
        self._conns.clear()
        self._tasks.clear()

    # ---- entry point ----------------------------------------------------------
    async def run(self) -> Report:
        if "demo" not in self.ep.futures_rest or "demo" not in self.ep.spot_rest:
            self.r.aborted = "integracijski test radi samo na DEMO endpointima"
            return self._finish()
        if not self.secrets.has_demo_keys():
            self.r.aborted = "nedostaju BINANCE_DEMO_API_KEY / BINANCE_DEMO_API_SECRET"
            return self._finish()
        self.c = self.c or make_clients(self.s, self.secrets)
        self.store = self.store or Store(Path(self.s.general.data_dir) / "integration.sqlite")
        try:
            if not await self.connectivity():
                return self._finish()
            await self.exchange_info()
            await self.account()
            clean = await self.foreign()
            await self.market_streams()
            await self.funding()
            listen_key = await self.private_streams()
            if self.o.orders:
                if clean:
                    await self.order_lifecycle(listen_key is not None)
                else:
                    self.r.add("Nalozi", "test naloga", "SKIP",
                               "račun ima strane pozicije/naloge - nalozi se ne testiraju (pravilo vlasnika)")
            await self.spot()
            if self.o.transfer:
                await self.transfer()
            await self.sapi_probe()
            self.usage()
        except Cancelled as e:
            self.r.aborted = str(e)
        except Exception as e:  # report, never crash without cleanup
            log.exception("integration test crashed")
            self.r.aborted = f"neočekivana greška: {type(e).__name__}: {e}"
        finally:
            await self._stop_bg()
            if self.o.orders:
                await self.cleanup()
            await self.c.aclose()
        return self._finish()

    def _finish(self) -> Report:
        self.r.finished_ms = int(time.time() * 1000)
        return self.r

    # ---- sections --------------------------------------------------------------
    async def connectivity(self) -> bool:
        sec = "Povezivanje"
        ok = True
        for name, client in (("futures", self.c.futures), ("spot", self.c.spot)):
            try:
                off = await client.sync_time()
                self.r.add(sec, f"{name} REST + vrijeme", "PASS", f"razlika sata {off} ms",
                           host=client.http.base_url, offset_ms=off)
            except ExchangeError as e:
                ok = False
                hint = " (HTTP 451 = Binance blokira lokaciju)" if e.http_status == 451 else ""
                self.r.add(sec, f"{name} REST + vrijeme", "FAIL", f"{e}{hint}")
        return ok

    async def exchange_info(self) -> None:
        sec = "Simboli i whitelist"
        syms = await self.c.futures.symbols(refresh=True)
        ex = self.s.exchange
        combos: dict[str, int] = defaultdict(int)
        for i in syms.values():
            if i.trading:
                combos[f"{i.contract_type or '-'}/{i.underlying_type or '-'}/{i.quote_asset}"] += 1
        white = [i.symbol for i in syms.values()
                 if parse.is_whitelisted_perp(i, ex.allowed_contract_types, ex.allowed_underlying_types, ex.quote_asset)]
        tradfi = sorted(i.symbol for i in syms.values() if "TRADIFI" in i.contract_type)[:15]
        self.r.add(sec, "exchangeInfo (demo)", "INFO", f"{len(syms)} simbola; whitelist {len(white)}",
                   combinations=dict(combos), tradfi_examples=tradfi,
                   underlying_types=sorted({i.underlying_type for i in syms.values()}))
        wanted = sorted(set(self.s.strategy_a.symbols) | set(self.s.strategy_c.symbols) | {self.o.symbol})
        missing = [w for w in wanted if w not in white]
        self.r.add(sec, "simboli A/C na whitelisti", "PASS" if not missing else "FAIL",
                   "svi su crypto PERPETUAL/COIN" if not missing else f"nisu na whitelisti: {missing}")
        if tradfi:
            leaked = [t for t in tradfi if t in white]
            self.r.add(sec, "TradFi isključeni", "PASS" if not leaked else "FAIL",
                       f"primjeri TradFi: {', '.join(tradfi[:5])}" if not leaked else f"procurilo: {leaked}")
        else:
            self.r.add(sec, "TradFi isključeni", "INFO", "demo exchangeInfo nema TRADIFI_PERPETUAL simbola")
        if self.o.compare_live_exchange_info:
            await self._compare_live(sec, syms)

    async def _compare_live(self, sec: str, demo_syms: dict) -> None:
        from ..exchange.binance.futures import BinanceFutures
        from ..exchange.binance.http import BinanceHttp
        live = BinanceFutures(BinanceHttp(self.s.exchange.live.futures_rest, timeout_s=15))
        try:
            ls = await live.symbols(refresh=True)
            ex = self.s.exchange
            lw = {i.symbol for i in ls.values() if parse.is_whitelisted_perp(
                i, ex.allowed_contract_types, ex.allowed_underlying_types, ex.quote_asset)}
            lt = sorted(i.symbol for i in ls.values() if "TRADIFI" in i.contract_type)
            ut = sorted({i.underlying_type for i in ls.values()})
            self.r.add(sec, "exchangeInfo (live, javni podaci)", "INFO",
                       f"{len(ls)} simbola, whitelist {len(lw)}, TradFi {len(lt)}; underlyingType: {ut}",
                       tradfi_examples=lt[:15], only_live=sorted(lw - set(demo_syms))[:30])
            leaked = [t for t in lt if t in lw]
            self.r.add(sec, "TradFi isključeni (live exchangeInfo)", "PASS" if not leaked else "FAIL",
                       "nijedan TradFi perp ne prolazi whitelist" if not leaked else f"procurilo: {leaked}")
        except ExchangeError as e:
            self.r.add(sec, "exchangeInfo (live, javni podaci)", "WARN", f"nedostupno: {e}")
        finally:
            await live.aclose()

    async def account(self) -> None:
        sec = "Račun"
        f = self.c.futures
        bal = await f.balances()
        usdt = next((b for b in bal if b.asset == "USDT"), None)
        if usdt is None:
            self.r.add(sec, "futures USDT saldo", "FAIL", "nema USDT u futures walletu")
        else:
            cap = Decimal(str(self.s.general.capital_cap_usdt))
            self.r.add(sec, "futures USDT saldo", "PASS",
                       f"margin balance {usdt.margin_balance}, dostupno {usdt.available}; "
                       f"baza za pozicije = min(saldo, cap {cap}) = {min(usdt.margin_balance, cap)}",
                       margin_balance=str(usdt.margin_balance), account_version=f.account_version)
        await self._mode_check(sec, "one-way position mode", f.dual_side_position, False, f.set_one_way_mode)
        await self._mode_check(sec, "single-asset mode", f.multi_assets_mode, False, f.set_single_asset_mode)
        try:
            cr = await f.commission_rate(self.o.symbol)
            self.r.add(sec, f"futures fee {self.o.symbol}", "INFO", f"maker {cr.maker}, taker {cr.taker}",
                       maker=str(cr.maker), taker=str(cr.taker))
        except ExchangeError as e:
            self.r.add(sec, f"futures fee {self.o.symbol}", "WARN", str(e))
        try:
            raw = await self.c.spot.commission_raw(self.o.spot_symbol)
            self.r.add(sec, f"spot fee {self.o.spot_symbol}", "INFO",
                       f"standard {raw.get('standardCommission')}, popust {raw.get('discount')}", raw=raw)
        except ExchangeError as e:
            self.r.add(sec, f"spot fee {self.o.spot_symbol}", "WARN", str(e))
        try:
            pos = await f.positions()
            has_liq = all("liquidationPrice" in p.raw for p in pos) if pos else None
            self.r.add(sec, "positionRisk", "PASS" if has_liq is not False else "FAIL",
                       f"verzija {f.position_risk_version}, polje liquidationPrice: "
                       f"{'da' if has_liq else ('nema pozicija za provjeru' if has_liq is None else 'NE')}",
                       version=f.position_risk_version)
        except ExchangeError as e:
            self.r.add(sec, "positionRisk", "FAIL", str(e))

    async def _mode_check(self, sec: str, name: str, getter, want: bool, setter) -> None:
        try:
            cur = await getter()
        except ExchangeError as e:
            self.r.add(sec, name, "FAIL", f"ne mogu pročitati: {e}")
            return
        if cur == want:
            self.r.add(sec, name, "PASS", "uključeno")
            return
        if not self.o.apply_settings:
            self.r.add(sec, name, "FAIL", "nije postavljeno (pokreni s --apply-settings kad nema pozicija)")
            return
        try:
            await setter()
            ok = (await getter()) == want
            self.r.add(sec, name, "PASS" if ok else "FAIL", "postavljeno testom" if ok else "promjena nije prošla")
        except ExchangeError as e:
            hint = " (-4531: COIN-M ima otvorene pozicije/naloge - javi vlasniku)" if e.code == -4531 else ""
            self.r.add(sec, name, "FAIL", f"{e}{hint}")

    async def foreign(self) -> bool:
        fa = await check_account(self.c.futures, self.c.spot, self.store)
        self.r.add("Strane pozicije i nalozi", "provjera pri pokretanju", "PASS" if fa.clean else "FAIL",
                   fa.summary(), items=fa.lines())
        return fa.clean

    async def market_streams(self) -> None:
        sec = "WebSocket tržišni podaci"
        sym = self.o.symbol.lower()
        base = self.ep.futures_ws
        got: dict[str, Any] = {"kline": 0, "kline_closed": 0, "mark": 0}

        def on_market(m: dict) -> None:
            d = unwrap(m)
            if d.get("e") == "kline":
                got["kline"] += 1
                if d.get("k", {}).get("x"):
                    got["kline_closed"] += 1
            elif d.get("e") == "markPriceUpdate":
                got["mark"] += 1
        url = futures_market_url(base, [f"{sym}@kline_1m", f"{sym}@markPrice@1s"])
        conn = self._bg(WsConnection(url, on_market, name="market"))
        end = time.monotonic() + self.o.market_ws_timeout_s
        while time.monotonic() < end and not got["kline_closed"]:
            self._check_cancel()
            await asyncio.sleep(0.5)
        ok = got["kline"] and got["mark"] and got["kline_closed"]
        self.r.add(sec, "routed /market (kline 1m + markPrice)", "PASS" if ok else "FAIL",
                   f"kline {got['kline']}, zatvorenih svijeća {got['kline_closed']}, markPrice {got['mark']}"
                   + ("" if ok else f"; zadnja greška: {conn.stats.last_error or '-'}"), url=url)

        pub = {"n": 0}
        purl = futures_public_url(base, [f"{sym}@depth20@500ms"])
        self._bg(WsConnection(purl, lambda m: pub.__setitem__("n", pub["n"] + 1), name="public"))
        legacy = {"n": 0}
        lurl = futures_legacy_url(base, [f"{sym}@markPrice@1s"])
        self._bg(WsConnection(lurl, lambda m: legacy.__setitem__("n", legacy["n"] + 1), name="legacy"))
        await asyncio.sleep(self.o.probe_wait_s)
        self.r.add(sec, "routed /public (depth)", "PASS" if pub["n"] else "FAIL", f"{pub['n']} poruka u {self.o.probe_wait_s:.0f} s")
        self.r.add(sec, "stari URL bez putanje (markPrice)", "INFO",
                   f"{legacy['n']} poruka u {self.o.probe_wait_s:.0f} s - " + ("demo još poslužuje stari URL" if legacy["n"]
                                                       else "kao live: stari URL ne šalje /market podatke"))
        await self._stop_bg()

    async def funding(self) -> None:
        sec = "Funding"
        f = self.c.futures
        try:
            info = await f.funding_info()
            pi = await f.premium_index(self.o.symbol)
            hist = await f.funding_rate_history(self.o.symbol, limit=5)
            times = [int(h["fundingTime"]) for h in hist]
            gaps_h = sorted({round((b - a) / 3_600_000) for a, b in zip(times, times[1:])})
            self.r.add(sec, "fundingInfo + povijest", "INFO",
                       f"fundingInfo: {len(info)} simbola s prilagođenim intervalom/capom; "
                       f"{self.o.symbol}: zadnji {pi.get('lastFundingRate')}, sljedeći {pi.get('nextFundingTime')}, "
                       f"razmak obračuna {gaps_h} h", fields=sorted(hist[0].keys()) if hist else [])
        except ExchangeError as e:
            self.r.add(sec, "fundingInfo + povijest", "WARN", str(e))

    async def private_streams(self) -> Optional[str]:
        sec = "WebSocket korisnički podaci"
        f = self.c.futures
        try:
            lk = await f.create_listen_key()
            await f.keepalive_listen_key()
            self.r.add(sec, "listenKey (kreiranje + keepalive)", "PASS")
        except ExchangeError as e:
            self.r.add(sec, "listenKey", "FAIL", str(e))
            return None
        base = self.ep.futures_ws
        events = list(FUTURES_USER_EVENTS)
        routed = self._bg(WsConnection(futures_private_url(base, lk, events),
                                       lambda m: self.ev.add("routed", m), name="private"))
        try:
            await asyncio.wait_for(routed.connected.wait(), 15)
            self.r.add(sec, "routed /private spajanje", "PASS", f"eventi: {'/'.join(events)}")
        except asyncio.TimeoutError:
            err = routed.stats.last_error
            routed.stop()
            events = [e for e in events if e != "CONDITIONAL_ORDER_TRIGGER_REJECT"]
            routed = self._bg(WsConnection(futures_private_url(base, lk, events),
                                           lambda m: self.ev.add("routed", m), name="private2"))
            try:
                await asyncio.wait_for(routed.connected.wait(), 15)
                self.r.add(sec, "routed /private spajanje", "WARN",
                           f"radi tek bez CONDITIONAL_ORDER_TRIGGER_REJECT (prva greška: {err})")
            except asyncio.TimeoutError:
                self.r.add(sec, "routed /private spajanje", "FAIL", f"ne spaja se: {routed.stats.last_error or err}")
        self._bg(WsConnection(f"{base.rstrip('/')}/ws/{lk}", lambda m: self.ev.add("legacy", m), name="legacy-user"))
        return lk

    async def order_lifecycle(self, have_ws: bool) -> None:
        sec = "Nalozi (futures demo)"
        f, sym = self.c.futures, self.o.symbol
        info = (await f.symbols())[sym]
        for name, coro in (("isolated margin", f.set_isolated(sym)), ("poluga 3x", f.set_leverage(sym, 3))):
            try:
                await coro
                self.r.add(sec, name, "PASS")
            except ExchangeError as e:
                self.r.add(sec, name, "FAIL", str(e))
                return
        try:
            cfg = await f.symbol_config(sym)
            self.r.add(sec, "symbolConfig", "INFO", json.dumps(cfg[0] if cfg else {}))
        except ExchangeError as e:
            self.r.add(sec, "symbolConfig", "WARN", str(e))
        self._check_cancel()

        mark = parse.dec((await f.premium_index(sym))["markPrice"])
        qty = round_qty_up(info.min_notional * Decimal("1.15") / mark, info.market_step_size or info.step_size)
        qty = max(qty, info.market_min_qty)
        entry_id = self.cid("entry")
        self.store.record_order(entry_id, market="futures", symbol=sym, strategy="TEST", purpose="entry",
                                side="BUY", type="MARKET", qty=qty)
        res = await f.place_order(sym, Side.BUY, "MARKET", qty, entry_id)
        if not res.order or res.order.status != "FILLED":
            self.r.add(sec, "market ulaz", "FAIL", f"{res.resolution.value} {res.error or res.order}")
            return
        self.store.update_order(entry_id, res.order.status, res.order.order_id)
        amt = await f.position_amount(sym)
        self.r.add(sec, "market ulaz", "PASS" if amt == qty else "FAIL",
                   f"kupljeno {qty} @ {res.order.avg_price}, pozicija na burzi {amt}")
        pos = next(p for p in await f.positions() if p.symbol == sym)
        self.r.add(sec, "liquidationPrice nakon ulaza", "PASS" if pos.liquidation_price > 0 else "WARN",
                   f"likvidacija {pos.liquidation_price}, mark {pos.mark_price}")
        if have_ws:
            e = await self.ev.wait_for("routed", lambda ev: ev.get("e") == "ORDER_TRADE_UPDATE"
                                       and _contains(ev, entry_id), 10)
            self.r.add(sec, "ORDER_TRADE_UPDATE za ulaz (routed)", "PASS" if e else "FAIL",
                       "stigao" if e else "nije stigao u 10 s")
        self._check_cancel()

        tick = info.tick_size
        s1 = self.cid("stop1")
        try:
            a1 = await f.place_stop_market(sym, Side.SELL, amt, round_price(mark * Decimal("0.97"), tick, "down"), s1,
                                           working_type=self.s.execution.stop_working_type,
                                           price_protect=self.s.execution.stop_price_protect)
            q1 = await f.query_algo_order(s1)
            self.r.add(sec, "algo STOP_MARKET (reduceOnly, quantity, MARK_PRICE)",
                       "PASS" if a1.status == "NEW" and q1.status == "NEW" else "FAIL",
                       f"REST {a1.status}, query {q1.status}, okidač {a1.trigger_price}", raw=a1.raw)
        except ExchangeError as e:
            self.r.add(sec, "algo STOP_MARKET", "FAIL", f"{e} - bez stopa nema daljnjih testova")
            return
        if have_ws:
            e = await self.ev.wait_for("routed", lambda ev: ev.get("e") == "ALGO_UPDATE" and _contains(ev, s1), 10)
            self.r.add(sec, "ALGO_UPDATE za stop (routed)", "PASS" if e else "FAIL",
                       "stigao" if e else "nije stigao u 10 s", sample=e or {})
        self._check_cancel()

        s2 = self.cid("stop2")
        try:
            await f.place_stop_market(sym, Side.SELL, amt, round_price(mark * Decimal("0.965"), tick, "down"), s2)
            await f.cancel_algo_order(s1)
            self.r.add(sec, "zamjena stopa: postavi-pa-otkaži", "PASS",
                       "Binance prihvaća drugi reduceOnly stop -> koristimo postavi novi, pa otkaži stari")
        except ReduceOnlyRejected as e:
            self.r.add(sec, "zamjena stopa: postavi-pa-otkaži", "INFO", f"drugi stop odbijen (-2022): {e}")
            await f.cancel_algo_order(s1)
            await f.place_stop_market(sym, Side.SELL, amt, round_price(mark * Decimal("0.965"), tick, "down"), s2)
            self.r.add(sec, "zamjena stopa: otkaži-pa-postavi", "PASS", "koristit ćemo otkaži-pa-postavi")
        self._check_cancel()

        extra: list[str] = []
        limit_hit = ""
        for k in range(self.o.stop_probe_max):
            cid = self.cid("probe", k)
            try:
                await f.place_stop_market(sym, Side.SELL, amt, round_price(mark * Decimal(str(0.95 - k * 0.002)),
                                                                           tick, "down"), cid)
                extra.append(cid)
            except MaxStopOrdersExceeded as e:
                limit_hit = f"-4045: prihvaćeno {len(extra) + 1} aktivnih stopova na simbolu, sljedeći odbijen ({e})"
                break
            except ExchangeError as e:
                limit_hit = f"druga greška nakon {len(extra) + 1} aktivnih stopova: {e}"
                break
        self.r.add(sec, "-4045 limit stopova", "INFO",
                   limit_hit or f"{len(extra) + 1} reduceOnly stopova u istom smjeru prihvaćeno bez greške "
                                f"(bot koristi najviše 3)", accepted=len(extra) + 1)
        for cid in extra:
            try:
                await f.cancel_algo_order(cid)
            except ExchangeError:
                pass
        self._check_cancel()

        try:
            await f.place_stop_market(sym, Side.SELL, amt, round_price(mark * Decimal("1.02"), tick, "up"),
                                      self.cid("instant"))
            now_amt = await f.position_amount(sym)
            self.r.add(sec, "-2021 (stop iznad cijene za long)", "WARN",
                       f"Binance je prihvatio stop koji bi se odmah okinuo; pozicija sada {now_amt}")
        except OrderWouldImmediatelyTrigger as e:
            self.r.add(sec, "-2021 (stop iznad cijene za long)", "PASS", f"odbijen kako treba: {e}")

        amt = await f.position_amount(sym)
        if amt > 0:
            close_id = self.cid("close")
            self.store.record_order(close_id, market="futures", symbol=sym, strategy="TEST", purpose="exit",
                                    side="SELL", type="MARKET", qty=amt)
            r = await f.place_order(sym, Side.SELL, "MARKET", amt, close_id, reduce_only=True)
            flat = await f.position_amount(sym) == 0
            self.r.add(sec, "reduceOnly izlaz s količinom s burze", "PASS" if flat else "FAIL",
                       f"{r.resolution.value}, pozicija nakon izlaza {await f.position_amount(sym)}")
            await asyncio.sleep(self.o.settle_s)
            try:
                q2 = await f.query_algo_order(s2)
                self.r.add(sec, "stop nakon zatvaranja pozicije", "INFO",
                           f"status stopa 3 s nakon zatvaranja: {q2.status} "
                           f"({'Binance ga sam ukida' if q2.status != 'NEW' else 'ostaje aktivan - bot ga mora otkazati'})")
            except ExchangeError as e:
                self.r.add(sec, "stop nakon zatvaranja pozicije", "INFO", f"upit: {e}")
        await f.cancel_everything(sym)
        left = [o for o in await f.open_orders(sym)] + [a for a in await f.open_algo_orders(sym)]
        self.r.add(sec, "otkazivanje svih naloga na simbolu", "PASS" if not left else "FAIL",
                   "nema otvorenih naloga" if not left else f"ostalo: {len(left)}")
        try:
            await f.place_order(sym, Side.SELL, "MARKET", qty, self.cid("flat"), reduce_only=True)
            self.r.add(sec, "-2022 (reduceOnly bez pozicije)", "FAIL",
                       "Binance je prihvatio reduceOnly nalog bez pozicije!")
        except ReduceOnlyRejected as e:
            self.r.add(sec, "-2022 (reduceOnly bez pozicije)", "PASS", f"odbijen kako treba: {e}")
        if have_ws:
            await asyncio.sleep(min(2.0, self.o.settle_s))
            rt, lg = self.ev.types("routed"), self.ev.types("legacy")
            need = {"ORDER_TRADE_UPDATE", "ACCOUNT_UPDATE", "ALGO_UPDATE"}
            self.r.add(sec, "korisnički eventi na routed /private", "PASS" if need <= set(rt) else "FAIL",
                       f"routed: {rt}; stari URL: {lg or 'ništa'}", routed=rt, legacy=lg,
                       samples={k: next((e for e in self.ev.events['routed'] if e.get('e') == k), {}) for k in need})

    async def cleanup(self) -> None:
        sec = "Čišćenje"
        if self.c is None:
            return
        f, sym = self.c.futures, self.o.symbol
        try:
            await f.sync_time()
            await f.cancel_everything(sym)
            amt = await f.position_amount(sym)
            if amt != 0:
                side = Side.SELL if amt > 0 else Side.BUY
                await f.place_order(sym, side, "MARKET", abs(amt), self.cid("cleanup"), reduce_only=True)
            amt = await f.position_amount(sym)
            left = len(await f.open_orders(sym)) + len(await f.open_algo_orders(sym))
            self.r.add(sec, f"{sym}: pozicija 0 i nema naloga", "PASS" if amt == 0 and not left else "FAIL",
                       f"pozicija {amt}, otvorenih naloga {left}")
        except Exception as e:
            self.r.add(sec, "čišćenje", "FAIL", f"{e} - PROVJERI RUČNO na demo računu!")

    async def spot(self) -> None:
        sec = "Spot demo"
        sp, sym = self.c.spot, self.o.spot_symbol
        try:
            bals = {b.asset: b for b in await sp.balances()}
            self.r.add(sec, "spot saldo", "INFO", ", ".join(f"{a} {b.free}" for a, b in list(bals.items())[:8]))
        except ExchangeError as e:
            self.r.add(sec, "spot saldo", "FAIL", str(e))
            return
        events: list[dict] = []
        stream = SpotUserDataStream(self.ep.spot_ws_api, self.secrets.spot_key, self.secrets.spot_secret,
                                    events.append, timestamp_ms=sp.http.timestamp_ms)
        self._tasks.append(asyncio.create_task(stream.run()))
        self._conns.append(stream.conn)
        try:
            await asyncio.wait_for(stream.subscribed.wait(), 15)
            self.r.add(sec, "userDataStream.subscribe.signature (HMAC)", "PASS",
                       f"subscriptionId {stream.subscription_id}")
        except asyncio.TimeoutError:
            self.r.add(sec, "userDataStream.subscribe.signature (HMAC)", "FAIL",
                       f"odgovor: {stream.last_response or stream.conn.stats.last_error or 'nema'}")
        if not self.o.spot_orders:
            self.r.add(sec, "spot market nalog", "SKIP", "pokreni s --spot-orders")
            return
        info = (await sp.symbols())[sym]
        price = await sp.ticker_price(sym)
        qty = round_qty_up(info.min_notional * Decimal("1.6") / price, info.market_step_size or info.step_size)
        buy_id = self.cid("spotbuy")
        self.store.record_order(buy_id, market="spot", symbol=sym, strategy="TEST", purpose="entry",
                                side="BUY", type="MARKET", qty=qty)
        r = await sp.place_order(sym, Side.BUY, "MARKET", qty, buy_id)
        o = r.order
        if o is None or o.status != "FILLED":
            self.r.add(sec, "spot market kupnja", "FAIL" if o is None else "WARN",
                       f"{r.resolution.value} status {o.status if o else '-'} expiryReason {o.expiry_reason if o else '-'}")
            return
        fee_base = sum(Decimal(str(fl.get("commission", 0))) for fl in o.raw.get("fills", [])
                       if fl.get("commissionAsset") == info.base_asset)
        self.r.add(sec, "spot market kupnja", "PASS", f"{o.executed_qty} @ {o.avg_price}, fee u {info.base_asset}: {fee_base}")
        await asyncio.sleep(min(2.0, self.o.settle_s))
        er = [e for e in events if e.get("e") == "executionReport"]
        self.r.add(sec, "executionReport preko WS API", "PASS" if er else "FAIL", f"{len(er)} eventa")
        sell_qty = round_qty_down(o.executed_qty - fee_base, info.market_step_size or info.step_size)
        if sell_qty * price >= info.min_notional:
            r2 = await sp.place_order(sym, Side.SELL, "MARKET", sell_qty, self.cid("spotsell"))
            self.r.add(sec, "spot market prodaja (samo kupljena količina)", "PASS" if r2.order and
                       r2.order.status == "FILLED" else "WARN",
                       f"{sell_qty}: {r2.order.status if r2.order else r2.resolution.value}")
        else:
            self.r.add(sec, "spot market prodaja", "INFO", f"ostatak {sell_qty} ispod min notional - ostaje na računu")

    async def transfer(self) -> None:
        sec = "Wallet / transfer"
        try:
            await self.c.spot.universal_transfer("MAIN_UMFUTURE", "USDT", Decimal("1"))
            await self.c.spot.universal_transfer("UMFUTURE_MAIN", "USDT", Decimal("1"))
            self.r.add(sec, "universal transfer spot <-> futures", "PASS", "1 USDT tamo i natrag")
        except ExchangeError as e:
            self.r.add(sec, "universal transfer spot <-> futures", "WARN",
                       f"ne radi u demo načinu ({e}) -> ručna raspodjela sredstava uz upozorenje")

    async def sapi_probe(self) -> None:
        try:
            d = await self.c.spot.api_restrictions()
            self.r.add("Wallet / transfer", "apiRestrictions (/sapi)", "INFO",
                       f"withdrawals: {d.get('enableWithdrawals')}, universal transfer: "
                       f"{d.get('permitsUniversalTransfer')}", raw=d)
            if d.get("enableWithdrawals"):
                self.r.add("Wallet / transfer", "ključ bez prava povlačenja", "FAIL",
                           "ključ IMA pravo povlačenja - isključi ga!")
        except ExchangeError as e:
            self.r.add("Wallet / transfer", "apiRestrictions (/sapi)", "INFO", f"nedostupno na demo: {e}")

    def usage(self) -> None:
        for name, cl in (("futures", self.c.futures.http), ("spot", self.c.spot.http)):
            u = cl.usage
            lat = sorted(u.latencies_ms)
            med = lat[len(lat) // 2] if lat else 0
            self.r.add("Limiti i latencija", name, "INFO",
                       f"zahtjeva {u.total_requests}, weight 1m {u.used_weight_1m}/{u.weight_limit_1m or '?'}, "
                       f"medijan latencije {med:.0f} ms")


async def run_demo_suite(settings: Settings, secrets: Secrets, opts: SuiteOptions, **kw: Any) -> Report:
    return await DemoSuite(settings, secrets, opts, **kw).run()
