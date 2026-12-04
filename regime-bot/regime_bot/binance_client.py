"""Minimalni klijent za Binance USDⓈ-M Futures REST API (samo standardna biblioteka).

Provjereno prema developers.binance.com (prosinac 2026):
  * live:  https://fapi.binance.com
  * demo:  https://demo-fapi.binance.com
  * uvjetni nalozi (STOP_MARKET, TAKE_PROFIT_MARKET, TRAILING_STOP_MARKET) od
    2025-12-09 idu preko POST /fapi/v1/algoOrder (algoType=CONDITIONAL,
    triggerPrice), a ne preko /fapi/v1/order.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

BASE_URLS = {
    "live": "https://fapi.binance.com",
    "demo": "https://demo-fapi.binance.com",
    "paper": "https://fapi.binance.com",  # paper koristi samo javne podatke
}


class BinanceAPIError(Exception):
    def __init__(self, status: int, code: int | None, msg: str):
        super().__init__(f"HTTP {status} / {code}: {msg}")
        self.status = status
        self.code = code
        self.msg = msg


class NetworkError(Exception):
    pass


def _param(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return format(v, "f")
    return v


def sign(secret: str, query: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


class BinanceFutures:
    def __init__(self, base_url: str, api_key: str | None = None, api_secret: str | None = None,
                 recv_window: int = 5000, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.api_secret = api_secret
        self.recv_window = recv_window
        self.timeout = timeout
        self.time_offset_ms = 0
        self.last_weight: str | None = None

    # ------------------------------------------------------------- transport
    def _request(self, method: str, path: str, params: dict | None = None, signed: bool = False):
        params = {k: _param(v) for k, v in (params or {}).items() if v is not None}
        headers = {"User-Agent": "regime-bot/1.0"}
        if signed:
            if not self.api_key or not self.api_secret:
                raise BinanceAPIError(0, None, "Nedostaju API ključevi (BINANCE_API_KEY / BINANCE_API_SECRET)")
            params["recvWindow"] = self.recv_window
            params["timestamp"] = int(time.time() * 1000) + self.time_offset_ms
            query = urllib.parse.urlencode(params)
            query += "&signature=" + sign(self.api_secret, query)
            headers["X-MBX-APIKEY"] = self.api_key
        else:
            query = urllib.parse.urlencode(params)
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        data = b"" if method in ("POST", "PUT", "DELETE") else None
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                self.last_weight = resp.headers.get("X-MBX-USED-WEIGHT-1M")
                body = resp.read()
        except urllib.error.HTTPError as e:
            raw = e.read()
            code, msg = None, raw.decode(errors="replace")[:300]
            try:
                j = json.loads(raw)
                code, msg = j.get("code"), j.get("msg", msg)
            except Exception:
                pass
            raise BinanceAPIError(e.code, code, msg) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            raise NetworkError(f"{method} {path}: {e}") from None
        return json.loads(body) if body else {}

    # ---------------------------------------------------------- javni podaci
    def server_time(self) -> int:
        return int(self._request("GET", "/fapi/v1/time")["serverTime"])

    def sync_time(self) -> int:
        t0 = time.time() * 1000
        st = self.server_time()
        t1 = time.time() * 1000
        self.time_offset_ms = int(st - (t0 + t1) / 2)
        return self.time_offset_ms

    def exchange_info(self) -> dict:
        return self._request("GET", "/fapi/v1/exchangeInfo")

    def klines(self, symbol: str, interval: str, limit: int = 300,
               start_time: int | None = None, end_time: int | None = None) -> list:
        return self._request("GET", "/fapi/v1/klines", {
            "symbol": symbol, "interval": interval, "limit": limit,
            "startTime": start_time, "endTime": end_time})

    def premium_index(self, symbol: str | None = None):
        return self._request("GET", "/fapi/v1/premiumIndex", {"symbol": symbol})

    def book_ticker(self, symbol: str) -> dict:
        return self._request("GET", "/fapi/v1/ticker/bookTicker", {"symbol": symbol})

    def funding_history(self, symbol: str, start_time: int | None = None,
                        end_time: int | None = None, limit: int = 1000) -> list:
        return self._request("GET", "/fapi/v1/fundingRate", {
            "symbol": symbol, "startTime": start_time, "endTime": end_time, "limit": limit})

    def funding_info(self) -> list:
        return self._request("GET", "/fapi/v1/fundingInfo")

    # --------------------------------------------------------- račun (signed)
    def position_mode(self) -> dict:
        return self._request("GET", "/fapi/v1/positionSide/dual", signed=True)

    def balance(self) -> list:
        try:
            return self._request("GET", "/fapi/v3/balance", signed=True)
        except BinanceAPIError as e:
            if e.status == 404:
                return self._request("GET", "/fapi/v2/balance", signed=True)
            raise

    def position_risk(self, symbol: str | None = None) -> list:
        try:
            return self._request("GET", "/fapi/v3/positionRisk", {"symbol": symbol}, signed=True)
        except BinanceAPIError as e:
            if e.status == 404:
                return self._request("GET", "/fapi/v2/positionRisk", {"symbol": symbol}, signed=True)
            raise

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        return self._request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": leverage}, signed=True)

    def set_margin_type(self, symbol: str, margin_type: str) -> dict:
        try:
            return self._request("POST", "/fapi/v1/marginType",
                                 {"symbol": symbol, "marginType": margin_type}, signed=True)
        except BinanceAPIError as e:
            if e.code == -4046:  # "No need to change margin type."
                return {"msg": "unchanged"}
            raise

    # ---------------------------------------------------------------- nalozi
    def new_order(self, **params) -> dict:
        return self._request("POST", "/fapi/v1/order", params, signed=True)

    def get_order(self, symbol: str, order_id: int) -> dict:
        return self._request("GET", "/fapi/v1/order", {"symbol": symbol, "orderId": order_id}, signed=True)

    def cancel_order(self, symbol: str, order_id: int) -> dict:
        return self._request("DELETE", "/fapi/v1/order", {"symbol": symbol, "orderId": order_id}, signed=True)

    def new_algo_order(self, **params) -> dict:
        params.setdefault("algoType", "CONDITIONAL")
        return self._request("POST", "/fapi/v1/algoOrder", params, signed=True)

    def cancel_algo_order(self, algo_id: int) -> dict:
        # Dokumentacija na jednom mjestu piše 'algoId', na drugom 'algoid'.
        try:
            return self._request("DELETE", "/fapi/v1/algoOrder", {"algoId": algo_id}, signed=True)
        except BinanceAPIError as e:
            if e.code in (-1102, -1104, -1101):
                return self._request("DELETE", "/fapi/v1/algoOrder", {"algoid": algo_id}, signed=True)
            raise

    def open_algo_orders(self, symbol: str | None = None) -> list:
        res = self._request("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol}, signed=True)
        if isinstance(res, dict):  # za svaki slučaj, ako odgovor bude omotan
            res = res.get("orders", res.get("rows", []))
        return res

    def user_trades(self, symbol: str, start_time: int | None = None, limit: int = 1000) -> list:
        return self._request("GET", "/fapi/v1/userTrades",
                             {"symbol": symbol, "startTime": start_time, "limit": limit}, signed=True)

    def income(self, symbol: str | None, income_type: str, start_time: int | None = None,
               limit: int = 1000) -> list:
        return self._request("GET", "/fapi/v1/income", {
            "symbol": symbol, "incomeType": income_type, "startTime": start_time, "limit": limit},
            signed=True)
