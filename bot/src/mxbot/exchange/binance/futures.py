"""Binance USD-M futures REST client (demo + live), behind `FuturesExchange`.

Conditional orders use the Algo Order API (POST /fapi/v1/algoOrder, algoType=CONDITIONAL)
since 2025-12-09. Stops are sent with reduceOnly + quantity (never closePosition).
"""
from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from typing import Any, Optional

from ..base import (AlgoOrder, AssetBalance, CommissionRates, FuturesExchange, Market, Order,
                    OrderResolution, Position, Side, SubmitResult, SymbolInfo)
from ..errors import (BINANCE_NO_CHANGE_CODES, ExchangeError, NotSupported, OrderNotFound,
                      UnknownExecutionStatus)
from . import parse
from .http import BinanceHttp

log = logging.getLogger("mxbot.exchange.futures")


class BinanceFutures(FuturesExchange):
    def __init__(self, http: BinanceHttp, *, unknown_status_queries: int = 5,
                 unknown_status_query_delay_s: float = 1.0):
        self.http = http
        self.unknown_queries = unknown_status_queries
        self.unknown_delay = unknown_status_query_delay_s
        self._symbols: dict[str, SymbolInfo] = {}
        self._raw_info: dict[str, Any] = {}
        self.position_risk_version = "v3"
        self.account_version = "v3"

    async def aclose(self) -> None:
        await self.http.aclose()

    # ---- public market data -------------------------------------------------
    async def sync_time(self) -> int:
        return await self.http.sync_time()

    async def server_time(self) -> int:
        return int((await self.http.request("GET", "/fapi/v1/time"))["serverTime"])

    async def exchange_info(self) -> dict[str, Any]:
        data = await self.http.request("GET", "/fapi/v1/exchangeInfo")
        self._raw_info = data
        for rl in data.get("rateLimits", []):
            if rl.get("rateLimitType") == "REQUEST_WEIGHT" and rl.get("interval") == "MINUTE":
                self.http.usage.weight_limit_1m = int(rl.get("limit", 0)) * int(rl.get("intervalNum", 1) or 1)
        return data

    async def symbols(self, refresh: bool = False) -> dict[str, SymbolInfo]:
        if refresh or not self._symbols:
            data = await self.exchange_info()
            self._symbols = {s["symbol"]: parse.symbol_info(s, Market.FUTURES) for s in data.get("symbols", [])}
        return self._symbols

    async def klines(self, symbol: str, interval: str, *, start_ms: Optional[int] = None,
                     end_ms: Optional[int] = None, limit: int = 500, mark_price: bool = False) -> list[list[Any]]:
        path = "/fapi/v1/markPriceKlines" if mark_price else "/fapi/v1/klines"
        return await self.http.request("GET", path, {"symbol": symbol, "interval": interval,
                                                     "startTime": start_ms, "endTime": end_ms, "limit": limit})

    async def premium_index(self, symbol: Optional[str] = None) -> Any:
        return await self.http.request("GET", "/fapi/v1/premiumIndex", {"symbol": symbol})

    async def funding_rate_history(self, symbol: str, start_ms: Optional[int] = None,
                                   end_ms: Optional[int] = None, limit: int = 1000) -> list[dict[str, Any]]:
        return await self.http.request("GET", "/fapi/v1/fundingRate",
                                       {"symbol": symbol, "startTime": start_ms, "endTime": end_ms, "limit": limit})

    async def funding_info(self) -> list[dict[str, Any]]:
        """Only symbols with an adjusted interval or cap/floor; others default to 8h."""
        return await self.http.request("GET", "/fapi/v1/fundingInfo")

    async def depth(self, symbol: str, limit: int = 20) -> dict[str, Any]:
        return await self.http.request("GET", "/fapi/v1/depth", {"symbol": symbol, "limit": limit})

    async def ticker_24h(self, symbol: Optional[str] = None) -> Any:
        return await self.http.request("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol})

    # ---- account ------------------------------------------------------------
    async def account(self) -> dict[str, Any]:
        try:
            return await self.http.request("GET", f"/fapi/{self.account_version}/account", signed=True)
        except NotSupported:
            if self.account_version == "v2":
                raise
            self.account_version = "v2"
            return await self.http.request("GET", "/fapi/v2/account", signed=True)

    async def balances(self) -> list[AssetBalance]:
        return parse.futures_assets(await self.account())

    async def positions(self) -> list[Position]:
        try:
            data = await self.http.request("GET", f"/fapi/{self.position_risk_version}/positionRisk", signed=True)
        except NotSupported:
            if self.position_risk_version == "v2":
                raise
            self.position_risk_version = "v2"
            data = await self.http.request("GET", "/fapi/v2/positionRisk", signed=True)
        return [parse.position(p) for p in data]

    async def open_positions(self) -> list[Position]:
        return [p for p in await self.positions() if p.is_open]

    async def position_amount(self, symbol: str) -> Decimal:
        """Actual position size from the exchange (used for every non-entry order, spec 6)."""
        for p in await self.positions():
            if p.symbol == symbol and p.position_side in ("BOTH", ""):
                return p.amount
        return Decimal(0)

    async def commission_rate(self, symbol: str) -> CommissionRates:
        d = await self.http.request("GET", "/fapi/v1/commissionRate", {"symbol": symbol}, signed=True)
        return CommissionRates(maker=parse.dec(d.get("makerCommissionRate")),
                               taker=parse.dec(d.get("takerCommissionRate")))

    async def dual_side_position(self) -> bool:
        d = await self.http.request("GET", "/fapi/v1/positionSide/dual", signed=True)
        return bool(d.get("dualSidePosition"))

    async def set_one_way_mode(self) -> None:
        await self._settings_call("/fapi/v1/positionSide/dual", {"dualSidePosition": False})

    async def multi_assets_mode(self) -> bool:
        d = await self.http.request("GET", "/fapi/v1/multiAssetsMargin", signed=True)
        return bool(d.get("multiAssetsMargin"))

    async def set_single_asset_mode(self) -> None:
        await self._settings_call("/fapi/v1/multiAssetsMargin", {"multiAssetsMargin": False})

    async def set_leverage(self, symbol: str, leverage: int) -> dict[str, Any]:
        return await self.http.request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": leverage},
                                       signed=True)

    async def set_isolated(self, symbol: str) -> None:
        await self._settings_call("/fapi/v1/marginType", {"symbol": symbol, "marginType": "ISOLATED"})

    async def symbol_config(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        return await self.http.request("GET", "/fapi/v1/symbolConfig", {"symbol": symbol}, signed=True)

    async def adl_quantile(self, symbol: Optional[str] = None) -> Any:
        return await self.http.request("GET", "/fapi/v1/adlQuantile", {"symbol": symbol}, signed=True)

    async def modify_isolated_margin(self, symbol: str, amount: Decimal, add: bool = True) -> dict[str, Any]:
        return await self.http.request("POST", "/fapi/v1/positionMargin",
                                       {"symbol": symbol, "amount": amount, "type": 1 if add else 2}, signed=True)

    async def income(self, start_ms: int, end_ms: int, income_type: Optional[str] = None,
                     symbol: Optional[str] = None, max_pages: int = 50) -> list[dict[str, Any]]:
        """Pages by time (the `page` parameter is gone since 2026-10-16)."""
        out: list[dict[str, Any]] = []
        cursor = start_ms
        for _ in range(max_pages):
            rows = await self.http.request("GET", "/fapi/v1/income", {
                "symbol": symbol, "incomeType": income_type, "startTime": cursor, "endTime": end_ms,
                "limit": 1000}, signed=True)
            out.extend(rows)
            if len(rows) < 1000:
                break
            cursor = int(rows[-1]["time"]) + 1
        return out

    async def user_trades(self, symbol: str, start_ms: Optional[int] = None, limit: int = 1000) -> list[dict[str, Any]]:
        """Own fills (Binance keeps them only 3 months: every execution is also stored locally)."""
        return await self.http.request("GET", "/fapi/v1/userTrades",
                                       {"symbol": symbol, "startTime": start_ms, "limit": limit}, signed=True)

    async def _settings_call(self, path: str, params: dict[str, Any]) -> None:
        try:
            await self.http.request("POST", path, params, signed=True)
        except ExchangeError as e:
            if e.code in BINANCE_NO_CHANGE_CODES:
                return
            raise

    # ---- listen key (user data stream) ---------------------------------------
    async def create_listen_key(self) -> str:
        return (await self.http.request("POST", "/fapi/v1/listenKey", api_key=True))["listenKey"]

    async def keepalive_listen_key(self) -> None:
        await self.http.request("PUT", "/fapi/v1/listenKey", api_key=True)

    async def close_listen_key(self) -> None:
        await self.http.request("DELETE", "/fapi/v1/listenKey", api_key=True)

    # ---- regular orders -----------------------------------------------------
    async def place_order(self, symbol: str, side: Side, type: str, quantity: Decimal, client_id: str, *,
                          price: Optional[Decimal] = None, reduce_only: bool = False,
                          time_in_force: Optional[str] = None) -> SubmitResult:
        params: dict[str, Any] = {
            "symbol": symbol, "side": side.value, "type": type, "quantity": quantity,
            "newClientOrderId": client_id, "newOrderRespType": "RESULT",
        }
        if price is not None:
            params["price"] = price
        if time_in_force:
            params["timeInForce"] = time_in_force
        if reduce_only:
            params["reduceOnly"] = True
        try:
            data = await self.http.request("POST", "/fapi/v1/order", params, signed=True)
            return SubmitResult(OrderResolution.PLACED, parse.order(data, Market.FUTURES))
        except UnknownExecutionStatus as e:
            log.warning("order %s status unknown (%s): looking it up, not resending", client_id, e)
            return await self.resolve_order(symbol, client_id, str(e))

    async def resolve_order(self, symbol: str, client_id: str, reason: str = "") -> SubmitResult:
        not_found = 0
        last = reason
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
        d = await self.http.request("GET", "/fapi/v1/order", {"symbol": symbol, "origClientOrderId": client_id},
                                    signed=True)
        return parse.order(d, Market.FUTURES)

    async def open_orders(self, symbol: Optional[str] = None) -> list[Order]:
        d = await self.http.request("GET", "/fapi/v1/openOrders", {"symbol": symbol}, signed=True)
        return [parse.order(o, Market.FUTURES) for o in d]

    async def cancel_order(self, symbol: str, client_id: str) -> Order:
        d = await self.http.request("DELETE", "/fapi/v1/order", {"symbol": symbol, "origClientOrderId": client_id},
                                    signed=True)
        return parse.order(d, Market.FUTURES)

    async def cancel_all_orders(self, symbol: str) -> None:
        await self.http.request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": symbol}, signed=True)

    # ---- algo (conditional) orders ------------------------------------------
    async def place_stop_market(self, symbol: str, side: Side, quantity: Decimal, trigger_price: Decimal,
                                client_algo_id: str, *, working_type: str = "MARK_PRICE",
                                price_protect: bool = False, reduce_only: bool = True) -> AlgoOrder:
        return await self.place_algo_order(symbol, side, "STOP_MARKET", quantity, trigger_price, client_algo_id,
                                           working_type=working_type, price_protect=price_protect,
                                           reduce_only=reduce_only)

    async def place_take_profit_market(self, symbol: str, side: Side, quantity: Decimal, trigger_price: Decimal,
                                       client_algo_id: str, *, working_type: str = "MARK_PRICE") -> AlgoOrder:
        return await self.place_algo_order(symbol, side, "TAKE_PROFIT_MARKET", quantity, trigger_price,
                                           client_algo_id, working_type=working_type, reduce_only=True)

    async def place_algo_order(self, symbol: str, side: Side, order_type: str, quantity: Decimal,
                               trigger_price: Decimal, client_algo_id: str, *, working_type: str,
                               price_protect: bool = False, reduce_only: bool = True) -> AlgoOrder:
        """Raises on anything but a confirmed placement. A lost response is resolved by
        clientAlgoId lookup; if that fails the caller must treat the stop as NOT placed."""
        params: dict[str, Any] = {
            "algoType": "CONDITIONAL", "symbol": symbol, "side": side.value, "type": order_type,
            "quantity": quantity, "triggerPrice": trigger_price,
            "workingType": working_type,                 # always explicit (API default: CONTRACT_PRICE)
            "priceProtect": "TRUE" if price_protect else "FALSE",
            "clientAlgoId": client_algo_id, "newOrderRespType": "RESULT",
        }
        if reduce_only:
            params["reduceOnly"] = True
        try:
            d = await self.http.request("POST", "/fapi/v1/algoOrder", params, signed=True)
            return parse.algo_order(d)
        except UnknownExecutionStatus as e:
            log.warning("algo order %s status unknown (%s): looking it up", client_algo_id, e)
            for i in range(self.unknown_queries):
                if i:
                    await asyncio.sleep(self.unknown_delay)
                try:
                    return await self.query_algo_order(client_algo_id)
                except OrderNotFound:
                    continue
                except ExchangeError:
                    continue
            raise UnknownExecutionStatus(f"algo order {client_algo_id} not confirmed after lookups",
                                         path="/fapi/v1/algoOrder") from None

    async def query_algo_order(self, client_algo_id: str) -> AlgoOrder:
        d = await self.http.request("GET", "/fapi/v1/algoOrder", {"clientAlgoId": client_algo_id}, signed=True)
        if not d or not isinstance(d, dict) or not d.get("algoId"):
            raise OrderNotFound(f"algo order {client_algo_id} not found", path="/fapi/v1/algoOrder")
        return parse.algo_order(d)

    async def open_algo_orders(self, symbol: Optional[str] = None) -> list[AlgoOrder]:
        d = await self.http.request("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol}, signed=True)
        rows = d.get("orders", d) if isinstance(d, dict) else d
        return [parse.algo_order(o) for o in rows or []]

    async def cancel_algo_order(self, client_algo_id: str) -> None:
        await self.http.request("DELETE", "/fapi/v1/algoOrder", {"clientAlgoId": client_algo_id}, signed=True)

    async def cancel_all_algo_orders(self, symbol: str) -> None:
        await self.http.request("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": symbol}, signed=True)

    async def cancel_everything(self, symbol: str) -> None:
        """Regular and algo orders on one symbol (used when a position reaches 0)."""
        await self.cancel_all_orders(symbol)
        await self.cancel_all_algo_orders(symbol)
