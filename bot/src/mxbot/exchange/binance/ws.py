"""Binance WebSocket clients.

USD-M futures streams use ROUTED paths (legacy URLs retired 2026-04-23):
  /public  - high-frequency data (depth, bookTicker)
  /market  - kline, markPrice, aggTrade, ...
  /private - user data: ?listenKey=...&events=A/B/C
A connection without the routed path only receives /public data: klines and user data
silently never arrive. Every stream therefore has a silence watchdog (`StreamStats`).

Spot user data no longer uses listenKey (retired 2026-02-20): it is a WebSocket API
subscription, `userDataStream.subscribe.signature`.
"""
from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional, Sequence, Union

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

from .signing import hmac_sha256_hex, ws_api_signature_payload

log = logging.getLogger("mxbot.exchange.ws")

# Events requested on /private. ALGO_UPDATE carries stop status and trigger rejections;
# CONDITIONAL_ORDER_TRIGGER_REJECT is still listed in the docs, so it is handled too.
FUTURES_USER_EVENTS = ("ORDER_TRADE_UPDATE", "ACCOUNT_UPDATE", "ALGO_UPDATE", "CONDITIONAL_ORDER_TRIGGER_REJECT",
                       "ACCOUNT_CONFIG_UPDATE")   # leverage changes: used at start-up to prove the stream works


def futures_market_url(base: str, streams: Sequence[str]) -> str:
    return f"{base.rstrip('/')}/market/stream?streams={'/'.join(streams)}"


def futures_public_url(base: str, streams: Sequence[str]) -> str:
    return f"{base.rstrip('/')}/public/stream?streams={'/'.join(streams)}"


def futures_private_url(base: str, listen_key: str, events: Sequence[str] = FUTURES_USER_EVENTS) -> str:
    return f"{base.rstrip('/')}/private/ws?listenKey={listen_key}&events={'/'.join(events)}"


def futures_legacy_url(base: str, streams: Sequence[str]) -> str:
    """Unrouted URL - only for the integration-test diagnostic, never for trading."""
    return f"{base.rstrip('/')}/stream?streams={'/'.join(streams)}"


def spot_stream_url(base: str, streams: Sequence[str]) -> str:
    return f"{base.rstrip('/')}/stream?streams={'/'.join(streams)}"


@dataclass
class StreamStats:
    connects: int = 0
    disconnects: int = 0
    messages: int = 0
    last_message_s: float = 0.0
    last_by_stream: dict[str, float] = field(default_factory=dict)
    last_error: str = ""

    def touch(self, stream: str) -> None:
        now = time.time()
        self.messages += 1
        self.last_message_s = now
        self.last_by_stream[stream] = now

    def silent_for(self, stream: Optional[str] = None, now: Optional[float] = None) -> float:
        now = now or time.time()
        last = self.last_by_stream.get(stream, 0.0) if stream else self.last_message_s
        return float("inf") if not last else now - last


Handler = Callable[[dict[str, Any]], Union[None, Awaitable[None]]]
UrlSource = Union[str, Callable[[], Awaitable[str]]]


class WsConnection:
    """Reconnecting JSON WebSocket. `url` may be an async factory (e.g. new listenKey)."""

    def __init__(self, url: UrlSource, on_message: Handler, *, name: str = "ws",
                 on_connect: Optional[Callable[["WsConnection"], Awaitable[None]]] = None,
                 ping_interval: float = 20.0, open_timeout: float = 10.0, max_backoff_s: float = 60.0,
                 proxy: Any = True):
        self._url = url
        self.on_message = on_message
        self.on_connect = on_connect
        self.name = name
        self.ping_interval = ping_interval
        self.open_timeout = open_timeout
        self.max_backoff_s = max_backoff_s
        self.proxy = proxy
        self.stats = StreamStats()
        self._stop = asyncio.Event()
        self._ws: Any = None
        self.connected = asyncio.Event()

    async def _resolve_url(self) -> str:
        return self._url if isinstance(self._url, str) else await self._url()

    async def send_json(self, obj: dict[str, Any]) -> None:
        if self._ws is None:
            raise ConnectionError(f"{self.name}: not connected")
        await self._ws.send(json.dumps(obj))

    def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            asyncio.ensure_future(self._ws.close())

    async def run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                url = await self._resolve_url()
                kwargs: dict[str, Any] = {"open_timeout": self.open_timeout, "ping_interval": self.ping_interval,
                                          "max_size": 8 * 1024 * 1024}
                if "proxy" in inspect.signature(connect.__init__).parameters:
                    kwargs["proxy"] = self.proxy
                if url.startswith("wss://"):
                    kwargs["ssl"] = _ssl_context()
                async with connect(url, **kwargs) as ws:
                    self._ws = ws
                    self.stats.connects += 1
                    self.connected.set()
                    backoff = 1.0
                    if self.on_connect:
                        await self.on_connect(self)
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except (TypeError, ValueError):
                            continue
                        self.stats.touch(_stream_name(msg))
                        res = self.on_message(msg)
                        if inspect.isawaitable(res):
                            await res
                        if self._stop.is_set():
                            break
            except (OSError, asyncio.TimeoutError, ConnectionClosed, InvalidHandshake, InvalidURI) as e:
                self.stats.last_error = f"{type(e).__name__}: {e}"
                log.warning("%s: connection problem: %s", self.name, self.stats.last_error)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # handler bug or factory failure: keep the stream alive
                self.stats.last_error = f"{type(e).__name__}: {e}"
                log.exception("%s: unexpected error", self.name)
            finally:
                if self._ws is not None:
                    self.stats.disconnects += 1
                self._ws = None
                self.connected.clear()
            if self._stop.is_set():
                break
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, self.max_backoff_s)


_SSL_CTX = None


def _ssl_context():
    """TLS context using certifi's CA bundle (same as httpx). Inside the Android app Python's
    default context has no system CA store, so wss:// would fail without this."""
    global _SSL_CTX
    if _SSL_CTX is None:
        import ssl
        try:
            import certifi
            _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            _SSL_CTX = ssl.create_default_context()
        import os
        extra = os.environ.get("SSL_CERT_FILE")
        if extra and os.path.exists(extra):
            _SSL_CTX.load_verify_locations(extra)
    return _SSL_CTX


def _stream_name(msg: dict[str, Any]) -> str:
    if "stream" in msg:                       # combined stream wrapper
        return str(msg["stream"])
    if "event" in msg and isinstance(msg["event"], dict):   # spot WS API user data
        return "user:" + str(msg["event"].get("e", "?"))
    if "e" in msg:
        return str(msg["e"])
    return "response" if "id" in msg else "?"


def unwrap(msg: dict[str, Any]) -> dict[str, Any]:
    """Combined stream {"stream":..., "data":{...}} -> data."""
    return msg["data"] if "stream" in msg and isinstance(msg.get("data"), dict) else msg


class SpotUserDataStream:
    """WebSocket API user data stream (`userDataStream.subscribe.signature`, HMAC key)."""

    def __init__(self, url: str, api_key: str, api_secret: str, on_event: Handler, *,
                 timestamp_ms: Callable[[], int], recv_window_ms: int = 5000, proxy: Any = True):
        self.api_key = api_key
        self._secret = api_secret
        self.on_event = on_event
        self.timestamp_ms = timestamp_ms
        self.recv_window_ms = recv_window_ms
        self._ids = itertools.count(1)
        self.subscribed = asyncio.Event()
        self.subscription_id: Optional[int] = None
        self.last_response: Optional[dict[str, Any]] = None
        self.conn = WsConnection(url, self._on_message, name="spot-user", on_connect=self._subscribe, proxy=proxy)

    def subscribe_request(self) -> dict[str, Any]:
        params: dict[str, Any] = {"apiKey": self.api_key, "recvWindow": self.recv_window_ms,
                                  "timestamp": self.timestamp_ms()}
        params["signature"] = hmac_sha256_hex(self._secret, ws_api_signature_payload(params))
        return {"id": next(self._ids), "method": "userDataStream.subscribe.signature", "params": params}

    async def _subscribe(self, conn: WsConnection) -> None:
        self.subscribed.clear()
        await conn.send_json(self.subscribe_request())

    async def _on_message(self, msg: dict[str, Any]) -> None:
        if "event" in msg and isinstance(msg["event"], dict):
            ev = msg["event"]
            if ev.get("e") == "eventStreamTerminated":
                log.warning("spot user stream terminated by server: resubscribing")
                await self._subscribe(self.conn)
            elif ev.get("e") == "serverShutdown":
                await self._reconnect_soon()
            res = self.on_event(ev)
            if inspect.isawaitable(res):
                await res
            return
        if "id" in msg:
            self.last_response = msg
            if msg.get("status") == 200:
                self.subscription_id = (msg.get("result") or {}).get("subscriptionId")
                self.subscribed.set()
            else:
                log.error("spot user stream subscribe failed: %s", msg.get("error"))
        elif msg.get("e") == "serverShutdown" or msg.get("event") == "serverShutdown":
            await self._reconnect_soon()

    async def _reconnect_soon(self) -> None:
        """serverShutdown arrives ~10 min before disconnection: reconnect now (resubscribes)."""
        log.warning("spot WS API server shutdown notice: reconnecting")
        if self.conn._ws is not None:
            await self.conn._ws.close()

    async def run(self) -> None:
        await self.conn.run()

    def stop(self) -> None:
        self.conn.stop()
