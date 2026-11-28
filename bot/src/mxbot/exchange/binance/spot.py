"""Binance spot REST client (Spot Demo Mode + live) and wallet (/sapi) calls.

Strategy B's spot leg: a MARKET order can EXPIRE under the price-range execution rule
(`expiryReason`); callers must treat an EXPIRED/partially filled market order as a
failed leg (owner decision, Phase 0).
"""
from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from typing import Any, Optional

from ..base import (AssetBalance, CommissionRates, Market, Order, OrderResolution, Side, SpotExchange,
                    SubmitResult, SymbolInfo)
from ..errors import ExchangeError, OrderNotFound, UnknownExecutionStatus
from . import parse
from .http import BinanceHttp

log = logging.getLogger("mxbot.exchange.spot")


class BinanceSpot(SpotExchange):
    def __init__(self, http: BinanceHttp, sapi: Optional[BinanceHttp] = None, *,
                 unknown_status_queries: int = 5, unknown_status_query_delay_s: float = 1.0):
        self.http = http
        self.sapi = sapi
        self.unknown_queries = unknown_status_queries
        self.unknown_delay = unknown_status_query_delay_s
        self._symbols: dict[str, SymbolInfo] = {}

    async def aclose(self) -> None:
        await self.http.aclose()
        if self.sapi is not None and self.sapi is not self.http:
            await self.sapi.aclose()

    async def sync_time(self) -> int:
        off = await self.http.sync_time()
        if self.sapi is not None and self.sapi is not self.http:
            self.sapi.time_offset_ms = off
        return off

    # ---- market data ---------------------------------------------------------
    async def exchange_info(self, symbols: Optional[list[str]] = None) -> dict[str, Any]:
        params = {"symbols": "[" + ",".join(f'"{s}"' for s in symbols) + "]"} if symbols else None
        data = await self.http.request("GET", "/api/v3/exchangeInfo", params)
        for rl in data.get("rateLimits", []):
            if rl.get("rateLimitType") == "REQUEST_WEIGHT" and rl.get("interval") == "MINUTE":
                self.http.usage.weight_limit_1m = int(rl.get("limit", 0)) * int(rl.get("intervalNum", 1) or 1)
        return data

    async def symbols(self, refresh: bool = False) -> dict[str, SymbolInfo]:
        if refresh or not self._symbols:
            data = await self.exchange_info()
            self._symbols = {s["symbol"]: parse.symbol_info(s, Market.SPOT) for s in data.get("symbols", [])}
        return self._symbols

    async def depth(self, symbol: str, limit: int = 20) -> dict[str, Any]:
        return await self.http.request("GET", "/api/v3/depth", {"symbol": symbol, "limit": limit})

    async def klines(self, symbol: str, interval: str, *, start_ms: Optional[int] = None,
                     end_ms: Optional[int] = None, limit: int = 500) -> list[list[Any]]:
        return await self.http.request("GET", "/api/v3/klines", {"symbol": symbol, "interval": interval,
                                                                 "startTime": start_ms, "endTime": end_ms,
                                                                 "limit": limit})

    async def ticker_price(self, symbol: str) -> Decimal:
        d = await self.http.request("GET", "/api/v3/ticker/price", {"symbol": symbol})
        return parse.dec(d.get("price"))

    # ---- account ---------------------------------------------------------------
    async def account(self) -> dict[str, Any]:
        return await self.http.request("GET", "/api/v3/account", {"omitZeroBalances": True}, signed=True)

    async def balances(self) -> list[AssetBalance]:
        return parse.spot_balances(await self.account())

    async def commission_rate(self, symbol: str) -> CommissionRates:
        d = await self.http.request("GET", "/api/v3/account/commission", {"symbol": symbol}, signed=True)
        # standard rates; the BNB discount (d["discount"]) is reported separately in commission_raw()
        std = d.get("standardCommission", {})
        return CommissionRates(maker=parse.dec(std.get("maker")), taker=parse.dec(std.get("taker")))

    async def commission_raw(self, symbol: str) -> dict[str, Any]:
        return await self.http.request("GET", "/api/v3/account/commission", {"symbol": symbol}, signed=True)

    # ---- orders ----------------------------------------------------------------
    async def place_order(self, symbol: str, side: Side, type: str, quantity: Decimal, client_id: str, *,
                          price: Optional[Decimal] = None, time_in_force: Optional[str] = None) -> SubmitResult:
        params: dict[str, Any] = {"symbol": symbol, "side": side.value, "type": type, "quantity": quantity,
                                  "newClientOrderId": client_id, "newOrderRespType": "FULL"}
        if price is not None:
            params["price"] = price
        if time_in_force:
            params["timeInForce"] = time_in_force
        try:
            d = await self.http.request("POST", "/api/v3/order", params, signed=True)
            return SubmitResult(OrderResolution.PLACED, parse.order(d, Market.SPOT))
        except UnknownExecutionStatus as e:
            log.warning("spot order %s status unknown (%s): looking it up, not resending", client_id, e)
            return await self.resolve_order(symbol, client_id, str(e))

    async def resolve_order(self, symbol: str, client_id: str, reason: str = "") -> SubmitResult:
        not_found, last = 0, reason
        for i in range(self.unknown_queries):
            if i:
                await asyncio.sleep(self.unknown_delay)
            try:
                return SubmitResult(OrderResolution.PLACED, await self.query_order(symbol, client_id))
            except OrderNotFound as e:
                not_found += 1
                last = str(e)
            except ExchangeError as e:
                last = str(e)
        res = OrderResolution.NOT_FOUND if not_found == self.unknown_queries else OrderResolution.UNRESOLVED
        return SubmitResult(res, None, last)

    async def query_order(self, symbol: str, client_id: str) -> Order:
        d = await self.http.request("GET", "/api/v3/order", {"symbol": symbol, "origClientOrderId": client_id},
                                    signed=True)
        return parse.order(d, Market.SPOT)

    async def cancel_order(self, symbol: str, client_id: str) -> Order:
        d = await self.http.request("DELETE", "/api/v3/order", {"symbol": symbol, "origClientOrderId": client_id},
                                    signed=True)
        return parse.order(d, Market.SPOT)

    async def open_orders(self, symbol: Optional[str] = None) -> list[Order]:
        d = await self.http.request("GET", "/api/v3/openOrders", {"symbol": symbol}, signed=True)
        return [parse.order(o, Market.SPOT) for o in d]

    # ---- wallet (/sapi) ----------------------------------------------------------
    def _sapi(self) -> BinanceHttp:
        if self.sapi is None:
            raise ExchangeError("no /sapi host configured")
        return self.sapi

    async def universal_transfer(self, transfer_type: str, asset: str, amount: Decimal) -> dict[str, Any]:
        """MAIN_UMFUTURE (spot -> USD-M) or UMFUTURE_MAIN. Needs 'Permits Universal Transfer'.
        Not documented for Spot Demo Mode: the integration test checks whether it works."""
        if transfer_type not in ("MAIN_UMFUTURE", "UMFUTURE_MAIN"):
            raise ValueError("only MAIN_UMFUTURE / UMFUTURE_MAIN are used by the bot")
        return await self._sapi().request("POST", "/sapi/v1/asset/transfer",
                                          {"type": transfer_type, "asset": asset, "amount": amount}, signed=True)

    async def api_restrictions(self) -> dict[str, Any]:
        return await self._sapi().request("GET", "/sapi/v1/account/apiRestrictions", signed=True)
