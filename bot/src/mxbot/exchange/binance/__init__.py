"""Binance adapter factory."""
from __future__ import annotations

from dataclasses import dataclass

from ...config import Secrets, Settings
from .futures import BinanceFutures
from .http import BinanceHttp
from .spot import BinanceSpot


@dataclass
class BinanceClients:
    futures: BinanceFutures
    spot: BinanceSpot

    async def aclose(self) -> None:
        await self.futures.aclose()
        await self.spot.aclose()


def make_clients(settings: Settings, secrets: Secrets) -> BinanceClients:
    """Demo endpoints unless mode is live (which the config refuses until Phase 7)."""
    ep = settings.endpoints()
    ex = settings.exchange
    common = dict(recv_window_ms=ex.recv_window_ms, timeout_s=ex.http_timeout_s,
                  max_weight_fraction=ex.max_weight_fraction)
    fut_http = BinanceHttp(ep.futures_rest, secrets.demo_api_key, secrets.demo_api_secret,
                           time_path="/fapi/v1/time", **common)
    spot_http = BinanceHttp(ep.spot_rest, secrets.spot_key, secrets.spot_secret, time_path="/api/v3/time", **common)
    sapi_http = spot_http if ep.sapi_rest.rstrip("/") == ep.spot_rest.rstrip("/") else BinanceHttp(
        ep.sapi_rest, secrets.spot_key, secrets.spot_secret, time_path="/api/v3/time", **common)
    q = dict(unknown_status_queries=ex.unknown_status_queries,
             unknown_status_query_delay_s=ex.unknown_status_query_delay_s)
    return BinanceClients(BinanceFutures(fut_http, **q), BinanceSpot(spot_http, sapi_http, **q))
