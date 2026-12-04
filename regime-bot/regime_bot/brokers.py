"""Izvršenje naloga: PaperBroker (simulacija) i BinanceBroker (demo / live).

Oba imaju isto sučelje pa engine ne mora znati radi li na papiru ili na burzi.
side je uvijek "BUY" ili "SELL".
"""
from __future__ import annotations

import itertools
import logging
import time
from dataclasses import dataclass
from decimal import Decimal

from .binance_client import BinanceAPIError, BinanceFutures
from .config import Config
from .util import fmt, now_ms

ORDER_PREFIX = "rb-"


@dataclass
class SymbolFilters:
    symbol: str
    tick: str
    step: str
    market_step: str
    min_qty: float
    min_notional: float
    status: str = "TRADING"


def parse_filters(exchange_info: dict) -> dict[str, SymbolFilters]:
    out = {}
    for s in exchange_info.get("symbols", []):
        f = {x["filterType"]: x for x in s.get("filters", [])}
        lot = f.get("LOT_SIZE", {})
        mlot = f.get("MARKET_LOT_SIZE", lot)
        out[s["symbol"]] = SymbolFilters(
            symbol=s["symbol"],
            tick=f.get("PRICE_FILTER", {}).get("tickSize", "0.0001"),
            step=lot.get("stepSize", "0.001"),
            market_step=mlot.get("stepSize", lot.get("stepSize", "0.001")),
            min_qty=float(lot.get("minQty", 0)),
            min_notional=float(f.get("MIN_NOTIONAL", {}).get("notional", 5)),
            status=s.get("status", "TRADING"),
        )
    return out


class StopWouldTrigger(Exception):
    """Stop bi se odmah okinuo — cijena je već prešla razinu."""


class PositionGone(Exception):
    """ReduceOnly odbijen — pozicije više nema."""


@dataclass
class ExitInfo:
    price: float
    qty: float
    fees_usd: float = 0.0
    funding_usd: float = 0.0
    net_usd: float | None = None   # ako burza da točan realizirani PnL (uklj. naknade)


_seq = itertools.count(1)


def client_id(symbol: str) -> str:
    return f"{ORDER_PREFIX}{symbol}-{now_ms()}-{next(_seq) % 100}"[:36]


# =================================================================== PAPER
class PaperBroker:
    name = "paper"

    def __init__(self, client: BinanceFutures, cfg: Config, log: logging.Logger):
        self.client = client
        self.log = log
        self.start_equity = cfg.bot.paper_equity_usd
        self.realized = 0.0
        self.maker_fee = cfg.execution.maker_fee_pct / 100.0
        self.taker_fee = cfg.execution.taker_fee_pct / 100.0
        self.slip = cfg.execution.paper_stop_slippage_pct / 100.0
        self.pos: dict[str, dict] = {}          # symbol -> {"amt", "entry"}
        self.orders: dict[int, dict] = {}
        self.stops: dict[int, dict] = {}
        self.exits: dict[str, ExitInfo] = {}
        self.funding_acc: dict[str, float] = {}
        self.exit_fees: dict[str, float] = {}
        self.marks: dict[str, dict] = {}
        self._next_funding: dict[str, tuple[int, float]] = {}
        self._ids = itertools.count(1)

    # ----------------------------------------------------------- pomoćno
    def _apply_fill(self, symbol: str, side: str, qty: float, price: float, fee_rate: float) -> None:
        sgn = 1.0 if side == "BUY" else -1.0
        p = self.pos.get(symbol, {"amt": 0.0, "entry": 0.0})
        amt, entry = p["amt"], p["entry"]
        fee = qty * price * fee_rate
        self.realized -= fee
        if amt == 0 or (amt > 0) == (sgn > 0):           # otvaranje / povećanje
            new_amt = amt + sgn * qty
            p["entry"] = (abs(amt) * entry + qty * price) / abs(new_amt)
            p["amt"] = new_amt
            self.funding_acc.setdefault(symbol, 0.0)
        else:                                             # zatvaranje / smanjenje
            close_qty = min(qty, abs(amt))
            pnl = (price - entry) * close_qty * (1.0 if amt > 0 else -1.0)
            self.realized += pnl
            p["amt"] = amt + sgn * close_qty
            self.exit_fees[symbol] = self.exit_fees.get(symbol, 0.0) + fee
            if abs(p["amt"]) < 1e-12:
                self.exits[symbol] = ExitInfo(price=price, qty=close_qty,
                                              fees_usd=self.exit_fees.pop(symbol, 0.0),
                                              funding_usd=self.funding_acc.pop(symbol, 0.0))
                p = {"amt": 0.0, "entry": 0.0}
        self.pos[symbol] = p

    def restore(self, symbol: str, side: str, qty: float, entry: float, stop: float) -> int:
        """Vrati paper poziciju nakon restarta bota."""
        self.pos[symbol] = {"amt": qty if side == "LONG" else -qty, "entry": entry}
        self.funding_acc.setdefault(symbol, 0.0)
        sid = next(self._ids)
        self.stops[sid] = {"symbol": symbol, "side": "SELL" if side == "LONG" else "BUY",
                           "qty": qty, "trigger": stop}
        return sid

    # -------------------------------------------------------------- sučelje
    def book(self, symbol: str) -> tuple[float, float]:
        bt = self.client.book_ticker(symbol)
        return float(bt["bidPrice"]), float(bt["askPrice"])

    def post_only(self, symbol: str, side: str, qty: Decimal, price: Decimal):
        bid, ask = self.book(symbol)
        px = float(price)
        if (side == "BUY" and px >= ask) or (side == "SELL" and px <= bid):
            return None                                   # bio bi taker -> odbijeno
        oid = next(self._ids)
        self.orders[oid] = {"symbol": symbol, "side": side, "qty": float(qty), "price": px,
                            "filled": 0.0, "status": "NEW"}
        return oid

    def order_fill(self, symbol: str, oid) -> tuple[str, float, float]:
        o = self.orders[oid]
        if o["status"] == "NEW":
            bid, ask = self.book(symbol)
            px = o["price"]
            hit = (ask <= px or bid < px) if o["side"] == "BUY" else (bid >= px or ask > px)
            if hit:
                self._apply_fill(symbol, o["side"], o["qty"], px, self.maker_fee)
                o["filled"], o["status"] = o["qty"], "FILLED"
        return o["status"], o["filled"], o["price"] if o["filled"] else 0.0

    def cancel(self, symbol: str, oid) -> tuple[float, float]:
        status, filled, avg = self.order_fill(symbol, oid)
        if status == "NEW":
            self.orders[oid]["status"] = "CANCELED"
        return filled, avg

    def ioc(self, symbol: str, side: str, qty: Decimal, cap: Decimal) -> tuple[float, float]:
        bid, ask = self.book(symbol)
        px = ask if side == "BUY" else bid
        if (side == "BUY" and px > float(cap)) or (side == "SELL" and px < float(cap)):
            return 0.0, 0.0
        self._apply_fill(symbol, side, float(qty), px, self.taker_fee)
        return float(qty), px

    def place_stop(self, symbol: str, close_side: str, qty: Decimal, trigger: Decimal):
        mark = self.marks.get(symbol, {}).get("mark")
        t = float(trigger)
        if mark and ((close_side == "SELL" and mark <= t) or (close_side == "BUY" and mark >= t)):
            raise StopWouldTrigger(f"{symbol} mark {mark} već preko stopa {t}")
        if abs(self.pos.get(symbol, {}).get("amt", 0.0)) < 1e-12:
            raise PositionGone(symbol)
        sid = next(self._ids)
        self.stops[sid] = {"symbol": symbol, "side": close_side, "qty": float(qty), "trigger": t}
        return sid

    def cancel_stop(self, symbol: str, stop_id) -> None:
        self.stops.pop(stop_id, None)

    def close_market(self, symbol: str, close_side: str, qty: Decimal) -> tuple[float, float]:
        amt = self.pos.get(symbol, {}).get("amt", 0.0)
        q = min(float(qty), abs(amt))
        if q <= 0:
            return 0.0, 0.0
        bid, ask = self.book(symbol)
        px = bid if close_side == "SELL" else ask
        self._apply_fill(symbol, close_side, q, px, self.taker_fee)
        return q, px

    def position_amounts(self) -> dict[str, float]:
        return {s: p["amt"] for s, p in self.pos.items() if abs(p["amt"]) > 1e-12}

    def exit_info(self, pos) -> ExitInfo:
        info = self.exits.pop(pos.symbol, None)
        if info is None:
            mark = self.marks.get(pos.symbol, {}).get("mark", pos.entry)
            info = ExitInfo(price=mark, qty=pos.qty_f)
        return info

    def on_tick(self, marks: dict[str, dict]) -> None:
        """Simulira funding naplate i okidanje stopova (po mark cijeni)."""
        self.marks = marks
        for sym, m in marks.items():
            nxt, rate = m.get("next", 0), m.get("rate", 0.0)
            prev = self._next_funding.get(sym)
            if prev and nxt > prev[0] and sym in self.pos and abs(self.pos[sym]["amt"]) > 0:
                amt = self.pos[sym]["amt"]
                pay = -amt * m["mark"] * prev[1]      # long plaća pozitivan funding
                self.realized += pay
                self.funding_acc[sym] = self.funding_acc.get(sym, 0.0) + pay
            if nxt:
                self._next_funding[sym] = (nxt, rate)
        for sid, st in list(self.stops.items()):
            m = marks.get(st["symbol"])
            if not m:
                continue
            mark, trig = m["mark"], st["trigger"]
            amt = self.pos.get(st["symbol"], {}).get("amt", 0.0)
            if abs(amt) < 1e-12:
                self.stops.pop(sid, None)
                continue
            if st["side"] == "SELL" and mark <= trig:
                px = min(mark, trig) * (1 - self.slip)
            elif st["side"] == "BUY" and mark >= trig:
                px = max(mark, trig) * (1 + self.slip)
            else:
                continue
            self._apply_fill(st["symbol"], st["side"], min(st["qty"], abs(amt)), px, self.taker_fee)
            self.stops.pop(sid, None)

    def equity(self) -> float:
        unreal = 0.0
        for sym, p in self.pos.items():
            mark = self.marks.get(sym, {}).get("mark")
            if mark and p["amt"]:
                unreal += (mark - p["entry"]) * p["amt"]
        return self.start_equity + self.realized + unreal


# ================================================================= BINANCE
class BinanceBroker:
    name = "binance"

    def __init__(self, client: BinanceFutures, cfg: Config, log: logging.Logger):
        self.client = client
        self.cfg = cfg
        self.log = log

    def book(self, symbol: str) -> tuple[float, float]:
        bt = self.client.book_ticker(symbol)
        return float(bt["bidPrice"]), float(bt["askPrice"])

    def post_only(self, symbol: str, side: str, qty: Decimal, price: Decimal):
        try:
            r = self.client.new_order(symbol=symbol, side=side, type="LIMIT", timeInForce="GTX",
                                      quantity=fmt(qty), price=fmt(price),
                                      newClientOrderId=client_id(symbol), newOrderRespType="RESULT")
        except BinanceAPIError as e:
            if e.code == -5022:          # post-only bi bio taker
                return None
            raise
        if r.get("status") == "EXPIRED" and float(r.get("executedQty", 0)) == 0:
            return None
        return int(r["orderId"])

    def order_fill(self, symbol: str, oid) -> tuple[str, float, float]:
        r = self.client.get_order(symbol, oid)
        return r.get("status", ""), float(r.get("executedQty", 0)), float(r.get("avgPrice", 0) or 0)

    def cancel(self, symbol: str, oid) -> tuple[float, float]:
        try:
            r = self.client.cancel_order(symbol, oid)
        except BinanceAPIError as e:
            if e.code != -2011:          # Unknown order (već ispunjen/otkazan)
                raise
            r = self.client.get_order(symbol, oid)
        if r.get("status") not in ("CANCELED", "FILLED", "EXPIRED", "EXPIRED_IN_MATCH"):
            r = self.client.get_order(symbol, oid)  # konačno stanje
        return float(r.get("executedQty", 0)), float(r.get("avgPrice", 0) or 0)

    def ioc(self, symbol: str, side: str, qty: Decimal, cap: Decimal) -> tuple[float, float]:
        r = self.client.new_order(symbol=symbol, side=side, type="LIMIT", timeInForce="IOC",
                                  quantity=fmt(qty), price=fmt(cap),
                                  newClientOrderId=client_id(symbol), newOrderRespType="RESULT")
        return float(r.get("executedQty", 0)), float(r.get("avgPrice", 0) or 0)

    def place_stop(self, symbol: str, close_side: str, qty: Decimal, trigger: Decimal):
        try:
            r = self.client.new_algo_order(
                symbol=symbol, side=close_side, type="STOP_MARKET", quantity=fmt(qty),
                triggerPrice=fmt(trigger), reduceOnly=True,
                workingType=self.cfg.execution.working_type,
                clientAlgoId=client_id(symbol), newOrderRespType="RESULT")
        except BinanceAPIError as e:
            if e.code == -2021:          # Order would immediately trigger
                raise StopWouldTrigger(e.msg) from None
            if e.code == -2022:          # ReduceOnly rejected
                raise PositionGone(e.msg) from None
            raise
        return int(r["algoId"])

    def cancel_stop(self, symbol: str, stop_id) -> None:
        if stop_id is None:
            return
        try:
            self.client.cancel_algo_order(int(stop_id))
        except BinanceAPIError as e:
            # već okinut / otkazan / ne postoji -> nije greška
            self.log.debug("cancel_stop %s %s: %s", symbol, stop_id, e)

    def close_market(self, symbol: str, close_side: str, qty: Decimal) -> tuple[float, float]:
        try:
            r = self.client.new_order(symbol=symbol, side=close_side, type="MARKET",
                                      quantity=fmt(qty), reduceOnly=True,
                                      newClientOrderId=client_id(symbol), newOrderRespType="RESULT")
        except BinanceAPIError as e:
            if e.code == -2022:
                return 0.0, 0.0
            raise
        return float(r.get("executedQty", 0)), float(r.get("avgPrice", 0) or 0)

    def position_amounts(self) -> dict[str, float]:
        out = {}
        for row in self.client.position_risk():
            if row.get("positionSide", "BOTH") != "BOTH":
                continue
            amt = float(row.get("positionAmt", 0))
            if abs(amt) > 0:
                out[row["symbol"]] = amt
        return out

    def bot_stops(self, symbol: str) -> list[dict]:
        rows = self.client.open_algo_orders(symbol)
        return [r for r in rows if str(r.get("clientAlgoId", "")).startswith(ORDER_PREFIX)]

    def exit_info(self, pos) -> ExitInfo:
        since = pos.opened_ms - 5_000
        trades = []
        for attempt in range(3):          # trade se ponekad pojavi s malim zakašnjenjem
            trades = [t for t in self.client.user_trades(pos.symbol, start_time=since)
                      if int(t.get("time", 0)) >= since]
            close_side = "SELL" if pos.side == "LONG" else "BUY"
            exits = [t for t in trades if t.get("side") == close_side]
            if exits:
                break
            time.sleep(1.5)
        close_side = "SELL" if pos.side == "LONG" else "BUY"
        exits = [t for t in trades if t.get("side") == close_side]
        qty = sum(float(t["qty"]) for t in exits)
        price = (sum(float(t["price"]) * float(t["qty"]) for t in exits) / qty) if qty else pos.entry
        realized = sum(float(t.get("realizedPnl", 0)) for t in trades)
        fees = sum(float(t.get("commission", 0)) for t in trades if t.get("commissionAsset") == "USDT")
        funding = 0.0
        try:
            for row in self.client.income(pos.symbol, "FUNDING_FEE", start_time=since):
                funding += float(row.get("income", 0))
        except BinanceAPIError as e:
            self.log.debug("income: %s", e)
        net = realized - fees + funding if qty else None
        return ExitInfo(price=price, qty=qty or pos.qty_f, fees_usd=fees, funding_usd=funding, net_usd=net)

    def on_tick(self, marks: dict) -> None:
        return None

    def equity(self) -> float | None:
        for row in self.client.balance():
            if row.get("asset") == "USDT":
                return float(row.get("balance", 0)) + float(row.get("crossUnPnl", 0) or 0)
        return None
