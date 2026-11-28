"""In-memory fake of the Binance REST endpoints the adapter uses (httpx.MockTransport).

It verifies signatures exactly like Binance (HMAC over the raw query string as sent),
keeps orders/positions, and lets tests inject failures per (method, path).
"""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
from collections import defaultdict, deque
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Optional
from urllib.parse import parse_qsl

import httpx

KEY, SECRET = "test-api-key-0001", "test-api-secret-0001"


@dataclass
class Injected:
    """status/body to return; `execute` = still perform the action (lost response)."""
    status: int = 200
    body: Any = None
    execute: bool = False
    exc: Optional[type[Exception]] = None


@dataclass
class FakeBinance:
    server_time: int = 1_764_316_800_000
    clock_skew_ms: int = 0
    orders: dict[str, dict] = field(default_factory=dict)
    algo: dict[str, dict] = field(default_factory=dict)
    positions: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    inject: dict[tuple[str, str], deque] = field(default_factory=lambda: defaultdict(deque))
    calls: list[tuple[str, str, dict]] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=lambda: {"X-MBX-USED-WEIGHT-1M": "10"})
    position_risk_v3: bool = True
    income_rows: list[dict] = field(default_factory=list)
    mark_price: Decimal = Decimal("50000")
    _ids: Any = field(default_factory=lambda: itertools.count(1000))
    extra_routes: dict[tuple[str, str], Callable[[dict], Any]] = field(default_factory=dict)

    def add_injection(self, method: str, path: str, inj: Injected, times: int = 1) -> None:
        for _ in range(times):
            self.inject[(method, path)].append(inj)

    def count(self, method: str, path: str) -> int:
        return sum(1 for m, p, _ in self.calls if m == method and p == path)

    # ---- transport ----------------------------------------------------------
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        raw_query = request.url.query.decode() if isinstance(request.url.query, bytes) else request.url.query
        params = dict(parse_qsl(raw_query, keep_blank_values=True))
        self.calls.append((method, path, params))
        if "signature" in params:
            payload = raw_query.rsplit("&signature=", 1)[0]
            expected = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
            if request.headers.get("X-MBX-APIKEY") != KEY or params["signature"] != expected:
                return self._err(400, -1022, "Signature for this request is not valid.")
            ts = int(params["timestamp"])
            if abs(ts - (self.server_time + self.clock_skew_ms)) > int(params.get("recvWindow", 5000)):
                return self._err(400, -1021, "Timestamp for this request is outside of the recvWindow.")
        q = self.inject.get((method, path))
        if q:
            inj = q.popleft()
            if inj.exc is not None:
                if inj.execute:
                    self._route(method, path, params)
                raise inj.exc("injected", request=request)
            if inj.execute:
                self._route(method, path, params)
            return httpx.Response(inj.status, content=json.dumps(inj.body) if not isinstance(inj.body, str)
                                  else inj.body.encode(), headers=self.headers)
        return self._route(method, path, params)

    def _ok(self, body: Any) -> httpx.Response:
        return httpx.Response(200, json=body, headers=self.headers)

    def _err(self, status: int, code: int, msg: str) -> httpx.Response:
        return httpx.Response(status, json={"code": code, "msg": msg}, headers=self.headers)

    # ---- routes -------------------------------------------------------------
    def _route(self, method: str, path: str, p: dict) -> httpx.Response:
        if (method, path) in self.extra_routes:
            out = self.extra_routes[(method, path)](p)
            return out if isinstance(out, httpx.Response) else self._ok(out)
        h: Optional[Callable[[dict], httpx.Response]] = {
            ("GET", "/fapi/v1/time"): lambda _: self._ok({"serverTime": self.server_time}),
            ("GET", "/api/v3/time"): lambda _: self._ok({"serverTime": self.server_time}),
            ("POST", "/fapi/v1/order"): self._new_order,
            ("GET", "/fapi/v1/order"): self._get_order,
            ("POST", "/fapi/v1/algoOrder"): self._new_algo,
            ("GET", "/fapi/v1/algoOrder"): self._get_algo,
            ("DELETE", "/fapi/v1/algoOrder"): self._del_algo,
            ("GET", "/fapi/v1/openAlgoOrders"): lambda q: self._ok(
                [a for a in self.algo.values() if a["algoStatus"] == "NEW"
                 and (not q.get("symbol") or a["symbol"] == q["symbol"])]),
            ("GET", "/fapi/v3/positionRisk"): self._pos_v3,
            ("GET", "/fapi/v2/positionRisk"): self._pos_v2,
            ("POST", "/fapi/v1/marginType"): lambda _: self._err(400, -4046, "No need to change margin type."),
            ("GET", "/fapi/v1/income"): self._income,
            ("POST", "/api/v3/order"): self._new_spot_order,
            ("GET", "/api/v3/order"): self._get_order,
        }.get((method, path))
        if h is None:
            return httpx.Response(404, text="Not Found")
        return h(p)

    def _new_order(self, p: dict) -> httpx.Response:
        if p.get("type") in ("STOP_MARKET", "TAKE_PROFIT_MARKET", "STOP", "TAKE_PROFIT", "TRAILING_STOP_MARKET"):
            return self._err(400, -4120, "Order type not supported for this endpoint. Please use the Algo Order API endpoints instead.")
        cid = p["newClientOrderId"]
        if cid in self.orders and self.orders[cid]["status"] == "NEW":
            return self._err(400, -4116, "ClientOrderId is duplicated.")
        qty = Decimal(p["quantity"])
        sign = 1 if p["side"] == "BUY" else -1
        if p.get("reduceOnly") == "true":
            cur = self.positions[p["symbol"]]
            if cur == 0 or (cur > 0) == (sign > 0):
                return self._err(400, -2022, "ReduceOnly Order is rejected.")
        self.positions[p["symbol"]] += sign * qty
        o = {"symbol": p["symbol"], "orderId": next(self._ids), "clientOrderId": cid, "side": p["side"],
             "type": p["type"], "status": "FILLED", "origQty": p["quantity"], "executedQty": p["quantity"],
             "avgPrice": str(self.mark_price), "price": "0", "reduceOnly": p.get("reduceOnly") == "true",
             "updateTime": self.server_time}
        self.orders[cid] = o
        return self._ok(o)

    def _new_spot_order(self, p: dict) -> httpx.Response:
        cid = p["newClientOrderId"]
        o = {"symbol": p["symbol"], "orderId": next(self._ids), "clientOrderId": cid, "side": p["side"],
             "type": p["type"], "status": "EXPIRED", "origQty": p["quantity"], "executedQty": "0",
             "cummulativeQuoteQty": "0", "price": "0", "expiryReason": "PRICE_RANGE",
             "transactTime": self.server_time}
        self.orders[cid] = o
        return self._ok(o)

    def _get_order(self, p: dict) -> httpx.Response:
        o = self.orders.get(p.get("origClientOrderId", ""))
        return self._ok(o) if o else self._err(400, -2013, "Order does not exist.")

    def _new_algo(self, p: dict) -> httpx.Response:
        if p.get("closePosition") == "true" and ("quantity" in p or "reduceOnly" in p):
            return self._err(400, -1102, "closePosition cannot be sent with quantity/reduceOnly")
        trig = Decimal(p["triggerPrice"])
        if (p["side"] == "SELL" and trig >= self.mark_price) or (p["side"] == "BUY" and trig <= self.mark_price):
            return self._err(400, -2021, "Order would immediately trigger.")
        a = {"algoId": next(self._ids), "clientAlgoId": p["clientAlgoId"], "algoType": "CONDITIONAL",
             "orderType": p["type"], "symbol": p["symbol"], "side": p["side"], "positionSide": "BOTH",
             "quantity": p.get("quantity", "0"), "algoStatus": "NEW", "triggerPrice": p["triggerPrice"],
             "workingType": p.get("workingType", "CONTRACT_PRICE"),
             "priceProtect": p.get("priceProtect", "FALSE") == "TRUE",
             "reduceOnly": p.get("reduceOnly") == "true", "closePosition": p.get("closePosition") == "true"}
        self.algo[p["clientAlgoId"]] = a
        return self._ok(a)

    def _get_algo(self, p: dict) -> httpx.Response:
        a = self.algo.get(p.get("clientAlgoId", ""))
        return self._ok(a) if a else self._err(400, -2013, "Order does not exist.")

    def _del_algo(self, p: dict) -> httpx.Response:
        a = self.algo.get(p.get("clientAlgoId", ""))
        if not a:
            return self._err(400, -2011, "Unknown order sent.")
        a["algoStatus"] = "CANCELED"
        return self._ok({"algoId": a["algoId"], "clientAlgoId": a["clientAlgoId"], "code": "200", "msg": "success"})

    def _pos_rows(self) -> list[dict]:
        return [{"symbol": s, "positionSide": "BOTH", "positionAmt": str(a), "entryPrice": str(self.mark_price),
                 "markPrice": str(self.mark_price), "liquidationPrice": "30000", "unRealizedProfit": "0",
                 "isolatedMargin": "10"} for s, a in self.positions.items()]

    def _pos_v3(self, _: dict) -> httpx.Response:
        return self._ok(self._pos_rows()) if self.position_risk_v3 else httpx.Response(404, text="Not Found")

    def _pos_v2(self, _: dict) -> httpx.Response:
        return self._ok([dict(r, leverage="3", marginType="isolated") for r in self._pos_rows()])

    def _income(self, p: dict) -> httpx.Response:
        start, end, limit = int(p["startTime"]), int(p["endTime"]), int(p.get("limit", 100))
        rows = [r for r in self.income_rows if start <= r["time"] <= end][:limit]
        return self._ok(rows)
