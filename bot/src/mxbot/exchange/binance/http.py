"""Signed Binance REST transport: time sync, weight tracking, error mapping."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

import httpx

from ..errors import (BINANCE_CODE_MAP, ExchangeError, IpBanned, RateLimited, RequestNotSent,
                      ServiceUnavailable, TimestampOutsideRecvWindow, UnknownExecutionStatus)
from .signing import encode_params, hmac_sha256_hex

log = logging.getLogger("mxbot.exchange.http")

USER_AGENT = "mxbot/0.1"


@dataclass
class UsageCounters:
    """Latest values of the X-MBX-* usage headers."""
    used_weight_1m: int = 0
    order_count_10s: int = 0
    order_count_1m: int = 0
    order_count_1d: int = 0
    weight_limit_1m: int = 0        # from exchangeInfo rateLimits (0 = unknown)
    updated_s: float = 0.0
    consecutive_errors: int = 0
    total_requests: int = 0
    last_error: str = ""
    latencies_ms: list[float] = field(default_factory=list)

    def parse(self, headers: httpx.Headers) -> None:
        for name, value in headers.items():
            n = name.lower()
            if not n.startswith("x-mbx-"):
                continue
            try:
                iv = int(value)
            except ValueError:
                continue
            if n.startswith("x-mbx-used-weight-1m"):
                self.used_weight_1m = iv
            elif n == "x-mbx-order-count-10s":
                self.order_count_10s = iv
            elif n == "x-mbx-order-count-1m":
                self.order_count_1m = iv
            elif n == "x-mbx-order-count-1d":
                self.order_count_1d = iv
        self.updated_s = time.time()


def _is_unknown_503(text: str) -> bool:
    return "unknown error" in text.lower()


class BinanceHttp:
    """One instance per REST host (futures / spot / sapi)."""

    def __init__(self, base_url: str, api_key: str = "", api_secret: str = "", *,
                 recv_window_ms: int = 5000, timeout_s: float = 10.0, max_weight_fraction: float = 0.8,
                 client: Optional[httpx.AsyncClient] = None, time_path: str = "/fapi/v1/time"):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._secret = api_secret
        self.recv_window_ms = recv_window_ms
        self.max_weight_fraction = max_weight_fraction
        self.time_path = time_path
        self.time_offset_ms = 0
        self.usage = UsageCounters()
        self._client = client or httpx.AsyncClient(timeout=timeout_s, headers={"User-Agent": USER_AGENT})
        self._own_client = client is None
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        if self._own_client:
            await self._client.aclose()

    # ---- time ---------------------------------------------------------------
    async def sync_time(self) -> int:
        t0 = time.time() * 1000
        data = await self.request("GET", self.time_path)
        t1 = time.time() * 1000
        server = int(data["serverTime"])
        self.time_offset_ms = int(server - (t0 + t1) / 2)
        return self.time_offset_ms

    def timestamp_ms(self) -> int:
        return int(time.time() * 1000) + self.time_offset_ms

    # ---- rate limit ---------------------------------------------------------
    async def _respect_weight(self) -> None:
        u = self.usage
        if not u.weight_limit_1m or not u.updated_s:
            return
        if u.used_weight_1m < u.weight_limit_1m * self.max_weight_fraction:
            return
        # the 1m window resets at the next full minute (server clock)
        now = time.time()
        if now - u.updated_s > 60:
            return
        wait = 60 - (self.timestamp_ms() / 1000) % 60 + 0.5
        log.warning("weight %s/%s near limit, pausing %.1fs", u.used_weight_1m, u.weight_limit_1m, wait)
        await asyncio.sleep(wait)

    # ---- request ------------------------------------------------------------
    async def request(self, method: str, path: str, params: Optional[Mapping[str, Any]] = None, *,
                      signed: bool = False, api_key: bool = False, _resynced: bool = False) -> Any:
        await self._respect_weight()
        p = dict(params or {})
        headers = {}
        if signed or api_key:
            if not self.api_key:
                raise ExchangeError("API key not configured", path=path)
            headers["X-MBX-APIKEY"] = self.api_key
        if signed:
            if not self._secret:
                raise ExchangeError("API secret not configured", path=path)
            p["recvWindow"] = self.recv_window_ms
            p["timestamp"] = self.timestamp_ms()
            query = encode_params(p)
            query += "&signature=" + hmac_sha256_hex(self._secret, query)
        else:
            query = encode_params(p)
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        self.usage.total_requests += 1
        t0 = time.perf_counter()
        try:
            resp = await self._client.request(method, url, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol) as e:
            self._error(f"connect: {e!r}")
            raise RequestNotSent(f"could not connect: {type(e).__name__}", path=path) from None
        except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as e:
            self._error(f"io: {e!r}")
            raise UnknownExecutionStatus(f"no response ({type(e).__name__}); request may have executed",
                                         path=path) from None
        self.usage.latencies_ms = (self.usage.latencies_ms + [(time.perf_counter() - t0) * 1000])[-200:]
        self.usage.parse(resp.headers)
        try:
            return self._handle(resp, path)
        except TimestampOutsideRecvWindow:
            if signed and not _resynced:
                # rejected before execution: safe to resync and send once more
                await self.sync_time()
                return await self.request(method, path, params, signed=signed, api_key=api_key, _resynced=True)
            raise

    def _error(self, msg: str) -> None:
        self.usage.consecutive_errors += 1
        self.usage.last_error = msg

    def _handle(self, resp: httpx.Response, path: str) -> Any:
        status, text = resp.status_code, resp.text
        body: Any = None
        try:
            body = resp.json() if text else None
        except (json.JSONDecodeError, ValueError):
            body = None
        if 200 <= status < 300 and not (isinstance(body, dict) and isinstance(body.get("code"), int)
                                         and body["code"] < 0):
            self.usage.consecutive_errors = 0
            return body
        code = body.get("code") if isinstance(body, dict) else None
        msg = body.get("msg", "") if isinstance(body, dict) else text[:300]
        self._error(f"{status} {code} {msg}")
        if status == 429:
            ra = float(resp.headers.get("Retry-After", "0") or 0)
            raise RateLimited(msg or "rate limited", retry_after_s=ra, code=code, http_status=status, path=path)
        if status == 418:
            raise IpBanned(msg or "IP banned", code=code, http_status=status, path=path)
        if status == 503 or (status >= 500 and code is None):
            if _is_unknown_503(msg or text):
                raise UnknownExecutionStatus(msg or "unknown error", code=code, http_status=status, path=path)
            raise ServiceUnavailable(msg or "service unavailable", code=code, http_status=status, path=path)
        if isinstance(code, int):
            cls = BINANCE_CODE_MAP.get(code, ExchangeError)
            raise cls(msg or "error", code=code, http_status=status, path=path)
        if status == 404:
            from ..errors import NotSupported
            raise NotSupported(f"endpoint not found: {text[:120]}", http_status=status, path=path)
        raise ExchangeError(msg or f"HTTP {status}", code=code, http_status=status, path=path)
