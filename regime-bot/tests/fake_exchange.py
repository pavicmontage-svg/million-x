"""Lažna Binance USDⓈ-M burza za testove (bez mreže).

Implementira iste metode kao BinanceFutures koje bot koristi i ponaša se
kao burza: post-only odbijanje (-5022), djelomična punjenja, reduceOnly
odbijanje (-2022), algo stopovi koji se okidaju kad cijena prijeđe razinu,
odbijanje stopa koji bi se odmah okinuo (-2021).
"""
from __future__ import annotations

import math
import time as _real_time
from decimal import Decimal

from regime_bot.binance_client import BinanceAPIError

H = 3_600_000
DAY = 86_400_000


class FakeClock:
    """Zamjena za modul `time` — sleep pomiče sat umjesto da čeka."""

    def __init__(self, start_s: float):
        self.t = start_s

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)

    def monotonic(self):
        return self.t

    strftime = staticmethod(_real_time.strftime)
    gmtime = staticmethod(_real_time.gmtime)


def _is_multiple(value: str, step: str) -> bool:
    v, s = Decimal(str(value)), Decimal(step)
    return (v / s) == (v / s).to_integral_value()


class FakeExchange:
    def __init__(self, clock: FakeClock):
        self.clock = clock
        self.time_offset_ms = 0
        self.specs: dict[str, dict] = {}
        self.bars: dict[str, list] = {}
        self.daily: dict[str, list] = {}
        self.price: dict[str, float] = {}
        self.funding_rate: dict[str, float] = {}
        self.spread = 0.0002
        self.positions: dict[str, dict] = {}
        self.orders: dict[int, dict] = {}
        self.algos: dict[int, dict] = {}
        self.trades: list[dict] = []
        self._id = 1000
        self.fill_after_queries = 1        # resting nalog se puni nakon N upita
        self.first_fill_fraction = 1.0     # npr. 0.5 = prvi nalog se puni samo do pola
        self._first_done = False
        self.calls: list[tuple] = []

    # ------------------------------------------------------------- postavljanje
    def now_ms(self) -> int:
        return int(self.clock.time() * 1000)

    def add_symbol(self, sym, closes, tick="0.01", step="0.01", min_notional=5.0, min_qty=None,
                   rate=0.0001, daily=None):
        self.specs[sym] = {"tick": tick, "step": step, "min_notional": min_notional,
                           "min_qty": min_qty if min_qty is not None else float(step)}
        now = self.now_ms()
        cur_open = (now // H) * H
        n = len(closes)
        rows = []
        prev = closes[0]
        for k, c in enumerate(closes):
            t = cur_open - (n - k) * H          # zadnja zatvorena svijeća počinje sat prije trenutne
            o = prev
            rows.append([t, o, max(o, c) * 1.002, min(o, c) * 0.998, c, 100.0])
            prev = c
        self.bars[sym] = rows
        self.price[sym] = closes[-1]
        self.funding_rate[sym] = rate
        self.positions[sym] = {"amt": 0.0, "entry": 0.0}
        if daily:
            day0 = (now // DAY) * DAY
            self.daily[sym] = [[day0 - (len(daily) - k) * DAY, c, c, c, c, 1.0] for k, c in enumerate(daily)]

    def book(self, sym):
        p = self.price[sym]
        return p * (1 - self.spread / 2), p * (1 + self.spread / 2)

    def _nid(self):
        self._id += 1
        return self._id

    def _fill(self, sym, side, qty, price, maker):
        pos = self.positions[sym]
        amt, entry = pos["amt"], pos["entry"]
        sgn = 1.0 if side == "BUY" else -1.0
        fee = qty * price * (0.0002 if maker else 0.0005)
        realized = 0.0
        if amt == 0 or (amt > 0) == (sgn > 0):
            new = amt + sgn * qty
            pos["entry"] = (abs(amt) * entry + qty * price) / abs(new)
            pos["amt"] = round(new, 10)
        else:
            cq = min(qty, abs(amt))
            realized = (price - entry) * cq * (1 if amt > 0 else -1)
            pos["amt"] = round(amt + sgn * cq, 10)
            if pos["amt"] == 0:
                pos["entry"] = 0.0
        self.trades.append({"symbol": sym, "side": side, "price": str(price), "qty": str(qty),
                            "realizedPnl": str(realized), "commission": str(fee),
                            "commissionAsset": "USDT", "time": self.now_ms()})

    def set_price(self, sym, px):
        """Pomakni cijenu i okini algo stopove koji su pređeni."""
        self.price[sym] = px
        for a in list(self.algos.values()):
            if a["symbol"] != sym or a["algoStatus"] != "NEW":
                continue
            trig = float(a["triggerPrice"])
            hit = (a["side"] == "SELL" and px <= trig) or (a["side"] == "BUY" and px >= trig)
            if not hit:
                continue
            amt = self.positions[sym]["amt"]
            closing = (a["side"] == "SELL" and amt > 0) or (a["side"] == "BUY" and amt < 0)
            if closing:
                self._fill(sym, a["side"], min(float(a["quantity"]), abs(amt)), px, False)
                a["algoStatus"] = "FINISHED"
            else:
                a["algoStatus"] = "EXPIRED"        # reduceOnly bez pozicije

    # ------------------------------------------------------------ javni API
    def sync_time(self):
        return 0

    def server_time(self):
        return self.now_ms()

    def exchange_info(self):
        out = []
        for sym, s in self.specs.items():
            out.append({"symbol": sym, "status": "TRADING", "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": s["tick"]},
                {"filterType": "LOT_SIZE", "stepSize": s["step"], "minQty": str(s["min_qty"])},
                {"filterType": "MARKET_LOT_SIZE", "stepSize": s["step"], "minQty": str(s["min_qty"])},
                {"filterType": "MIN_NOTIONAL", "notional": str(s["min_notional"])}]})
        return {"symbols": out}

    def klines(self, symbol, interval, limit=300, start_time=None, end_time=None):
        self.calls.append(("klines", symbol, interval))
        now = self.now_ms()
        if interval == "1d":
            rows = self.daily.get(symbol, [])
            res = [[t, str(o), str(h), str(l), str(c), str(v), t + DAY - 1] for t, o, h, l, c, v in rows]
            cur = (now // DAY) * DAY
            p = self.price[symbol]
            res.append([cur, str(p), str(p), str(p), str(p), "1", cur + DAY - 1])   # dan u tijeku
            return res[-limit:]
        res = [[t, str(o), str(h), str(l), str(c), str(v), t + H - 1] for t, o, h, l, c, v in self.bars[symbol]]
        cur = (now // H) * H
        p = self.price[symbol]
        res.append([cur, str(p), str(p), str(p), str(p), "1", cur + H - 1])         # svijeća u tijeku
        return res[-limit:]

    def premium_index(self, symbol=None):
        nxt = ((self.now_ms() // (8 * H)) + 1) * 8 * H
        rows = [{"symbol": s, "markPrice": str(p), "lastFundingRate": str(self.funding_rate[s]),
                 "nextFundingTime": nxt} for s, p in self.price.items()]
        return [r for r in rows if symbol in (None, r["symbol"])]

    def book_ticker(self, symbol):
        b, a = self.book(symbol)
        return {"symbol": symbol, "bidPrice": str(b), "askPrice": str(a)}

    def funding_info(self):
        return []

    def funding_history(self, symbol, start_time=None, end_time=None, limit=1000):
        return []

    # ------------------------------------------------------------ račun
    def position_mode(self):
        return {"dualSidePosition": False}

    def balance(self):
        return [{"asset": "USDT", "balance": "5000", "crossUnPnl": "0", "availableBalance": "5000"}]

    def position_risk(self, symbol=None):
        return [{"symbol": s, "positionAmt": str(p["amt"]), "entryPrice": str(p["entry"]), "positionSide": "BOTH"}
                for s, p in self.positions.items() if p["amt"] != 0 and symbol in (None, s)]

    def set_leverage(self, symbol, leverage):
        self.calls.append(("leverage", symbol, leverage))
        return {}

    def set_margin_type(self, symbol, margin_type):
        self.calls.append(("margin", symbol, margin_type))
        return {}

    # ------------------------------------------------------------ nalozi
    def _check(self, sym, qty, price=None):
        s = self.specs[sym]
        assert _is_multiple(qty, s["step"]), f"qty {qty} nije višekratnik {s['step']}"
        if price is not None:
            assert _is_multiple(price, s["tick"]), f"cijena {price} nije višekratnik {s['tick']}"

    def new_order(self, **p):
        self.calls.append(("new_order", p))
        sym, side, typ = p["symbol"], p["side"], p["type"]
        qty = float(p["quantity"])
        self._check(sym, p["quantity"], p.get("price"))
        bid, ask = self.book(sym)
        if typ == "LIMIT":
            price = float(p["price"])
            if p["timeInForce"] == "GTX":
                if (side == "BUY" and price >= ask) or (side == "SELL" and price <= bid):
                    raise BinanceAPIError(400, -5022, "Due to the order could not be executed as maker, "
                                                      "the Post Only order will be rejected.")
                oid = self._nid()
                self.orders[oid] = {"orderId": oid, "symbol": sym, "side": side, "price": price, "origQty": qty,
                                    "executedQty": 0.0, "avgPrice": 0.0, "status": "NEW", "queries": 0}
                return self._view(oid)
            if p["timeInForce"] == "IOC":
                oid = self._nid()
                ok = (side == "BUY" and ask <= price) or (side == "SELL" and bid >= price)
                px = ask if side == "BUY" else bid
                if ok:
                    self._fill(sym, side, qty, px, False)
                self.orders[oid] = {"orderId": oid, "symbol": sym, "side": side, "price": price, "origQty": qty,
                                    "executedQty": qty if ok else 0.0, "avgPrice": px if ok else 0.0,
                                    "status": "FILLED" if ok else "EXPIRED", "queries": 0}
                return self._view(oid)
        if typ == "MARKET":
            amt = self.positions[sym]["amt"]
            if p.get("reduceOnly") in (True, "true"):
                closing = (side == "SELL" and amt > 0) or (side == "BUY" and amt < 0)
                if not closing:
                    raise BinanceAPIError(400, -2022, "ReduceOnly Order is rejected.")
                qty = min(qty, abs(amt))
            px = ask if side == "BUY" else bid
            self._fill(sym, side, qty, px, False)
            oid = self._nid()
            self.orders[oid] = {"orderId": oid, "symbol": sym, "side": side, "price": 0.0, "origQty": qty,
                                "executedQty": qty, "avgPrice": px, "status": "FILLED", "queries": 0}
            return self._view(oid)
        raise AssertionError(f"neočekivan nalog {p}")

    def _view(self, oid):
        o = self.orders[oid]
        return {"orderId": oid, "symbol": o["symbol"], "status": o["status"], "side": o["side"],
                "executedQty": str(o["executedQty"]), "avgPrice": str(o["avgPrice"]), "origQty": str(o["origQty"])}

    def get_order(self, symbol, order_id):
        o = self.orders[order_id]
        if o["status"] in ("NEW", "PARTIALLY_FILLED"):
            o["queries"] += 1
            if o["status"] == "NEW" and o["queries"] >= self.fill_after_queries:
                frac = self.first_fill_fraction if not self._first_done else 1.0
                self._first_done = True
                step = Decimal(self.specs[symbol]["step"])
                q = float((Decimal(str(o["origQty"] * frac)) / step).to_integral_value(rounding="ROUND_DOWN") * step)
                if q > 0:
                    self._fill(symbol, o["side"], q, o["price"], True)
                    o["executedQty"], o["avgPrice"] = q, o["price"]
                    o["status"] = "FILLED" if math.isclose(q, o["origQty"]) else "PARTIALLY_FILLED"
        return self._view(order_id)

    def cancel_order(self, symbol, order_id):
        o = self.orders.get(order_id)
        if not o or o["status"] in ("FILLED", "CANCELED", "EXPIRED"):
            raise BinanceAPIError(400, -2011, "Unknown order sent.")
        o["status"] = "CANCELED"
        return self._view(order_id)

    def new_algo_order(self, **p):
        self.calls.append(("new_algo", p))
        assert p.get("algoType", "CONDITIONAL") == "CONDITIONAL"
        assert p["type"] == "STOP_MARKET" and p.get("reduceOnly") is True
        assert "stopPrice" not in p and "closePosition" not in p
        sym, side = p["symbol"], p["side"]
        self._check(sym, p["quantity"], p["triggerPrice"])
        trig, mark = float(p["triggerPrice"]), self.price[sym]
        if (side == "SELL" and mark <= trig) or (side == "BUY" and mark >= trig):
            raise BinanceAPIError(400, -2021, "Order would immediately trigger.")
        aid = self._nid()
        self.algos[aid] = {"algoId": aid, "clientAlgoId": p.get("clientAlgoId", ""), "symbol": sym, "side": side,
                           "quantity": p["quantity"], "triggerPrice": p["triggerPrice"], "algoStatus": "NEW"}
        return dict(self.algos[aid])

    def cancel_algo_order(self, algo_id):
        a = self.algos.get(int(algo_id))
        if not a or a["algoStatus"] != "NEW":
            raise BinanceAPIError(400, -2011, "Unknown order sent.")
        a["algoStatus"] = "CANCELED"
        return {"algoId": algo_id, "code": "200", "msg": "success"}

    def open_algo_orders(self, symbol=None):
        return [dict(a) for a in self.algos.values() if a["algoStatus"] == "NEW" and symbol in (None, a["symbol"])]

    def user_trades(self, symbol, start_time=None, limit=1000):
        return [t for t in self.trades if t["symbol"] == symbol and (start_time is None or t["time"] >= start_time)]

    def income(self, symbol, income_type, start_time=None, limit=1000):
        return []

    # pomoćno za testove
    def open_algos(self, sym):
        return [a for a in self.algos.values() if a["symbol"] == sym and a["algoStatus"] == "NEW"]
