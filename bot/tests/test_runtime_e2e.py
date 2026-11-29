"""End-to-end: `BotRuntime.run()` in paper mode against a fake exchange (REST via httpx mock,
WebSocket via a local server). Start -> history -> streams -> signal on a 4h close -> paper
entry -> stop hit -> exit -> STOP file -> clean shutdown."""
import asyncio
import json
import time

import httpx
import numpy as np
import pytest
from websockets.asyncio.server import serve

from mxbot.config import Secrets, load_settings
from mxbot.exchange.binance.futures import BinanceFutures
from mxbot.exchange.binance.http import BinanceHttp
from mxbot.live.runtime import BotRuntime
from mxbot.monitoring.notify import ConsoleNotifier
from mxbot.storage import Store
from mxbot.storage.db import LiveState
from test_runtime_paper import synthetic_breakout

H4 = 4 * 3_600_000


async def test_paper_bot_full_cycle(tmp_path, monkeypatch):
    t, o, h, l, c, v = synthetic_breakout()
    # align the series so that its LAST bar closed 10 s ago (on a fake clock)
    real_now = int(time.time() * 1000)
    last_close = (real_now // H4) * H4
    t = t - t[-1] + last_close - H4
    offset = (last_close + 10_000) - real_now
    fake_now = lambda: int(time.time() * 1000) + offset
    for mod in ("mxbot.live.market", "mxbot.live.runtime", "mxbot.runtime.clock"):
        monkeypatch.setattr(f"{mod}.now_ms", fake_now)
    n_rest = len(c) - 1                    # REST history ends one bar early; the last bar comes via WS
    rows = [[int(t[i]), str(o[i]), str(h[i]), str(l[i]), str(c[i]), str(v[i]), int(t[i]) + H4 - 1]
            for i in range(len(c))]

    def handler(req: httpx.Request) -> httpx.Response:
        p, q = req.url.path, dict(req.url.params)
        if p == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": fake_now()})
        if p == "/fapi/v1/exchangeInfo":
            return httpx.Response(200, json={"symbols": [{
                "symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "underlyingType": "COIN",
                "baseAsset": "BTC", "quoteAsset": "USDT", "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
                    {"filterType": "MIN_NOTIONAL", "notional": "5"}]}]})
        if p == "/fapi/v1/klines":
            end = int(q.get("endTime", 2 ** 62))
            lim = int(q.get("limit", 500))
            sel = [r for r in rows[:n_rest] if r[0] <= end][-lim:]
            return httpx.Response(200, json=sel)
        if p == "/fapi/v1/premiumIndex":
            return httpx.Response(200, json={"symbol": "BTCUSDT", "markPrice": str(c[-1]), "lastFundingRate": "0.0001"})
        if p == "/fapi/v1/fundingRate":
            return httpx.Response(200, json=[{"fundingTime": 0, "fundingRate": "0.0001"},
                                             {"fundingTime": 28_800_000, "fundingRate": "0.0001"}])
        if p == "/fapi/v1/depth":
            return httpx.Response(200, json={"bids": [[str(c[-1] * 0.9999), "1000"]], "asks": [[str(c[-1] * 1.0001), "1000"]]})
        return httpx.Response(404)

    md = BinanceFutures(BinanceHttp("https://fake", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))))
    state: dict = {"stop_price": None}

    async def ws_handler(ws):
        assert ws.request.path.startswith("/market/")
        k = len(c) - 1
        for _ in range(20):                          # mark prices so the watchdog sees fresh streams
            await ws.send(json.dumps({"stream": "btcusdt@markPrice@1s",
                                      "data": {"e": "markPriceUpdate", "s": "BTCUSDT", "p": str(c[-1])}}))
            await ws.send(json.dumps({"stream": "btcusdt@kline_4h", "data": {"e": "kline", "s": "BTCUSDT",
                                      "k": {"t": int(t[k]) + H4, "o": "1", "h": "1", "l": "1", "c": "1", "v": "1", "x": False}}}))
            await asyncio.sleep(0.05)
        await ws.send(json.dumps({"stream": "btcusdt@kline_4h", "data": {"e": "kline", "s": "BTCUSDT", "k": {
            "t": int(t[k]), "o": str(o[k]), "h": str(h[k]), "l": str(l[k]), "c": str(c[k]), "v": str(v[k]), "x": True}}}))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if state["stop_price"]:
                break
        await ws.send(json.dumps({"stream": "btcusdt@markPrice@1s", "data": {
            "e": "markPriceUpdate", "s": "BTCUSDT", "p": str(state["stop_price"] * 0.99)}}))
        while ws.state.name == "OPEN":
            await asyncio.sleep(0.1)

    async with serve(ws_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        s = load_settings(overrides={
            "general": {"data_dir": str(tmp_path)},
            "strategy_a": {"enabled": True, "symbols": ["BTCUSDT"]},
            "monitoring": {"heartbeat_interval_s": 0.2},
            "exchange": {"live": {"futures_rest": "https://fake", "futures_ws": f"ws://127.0.0.1:{port}",
                                  "spot_rest": "https://x", "spot_ws_api": "wss://x", "spot_ws_stream": "wss://x",
                                  "sapi_rest": "https://x"}}})
        rt = BotRuntime(s, Secrets(), "paper", notifier=ConsoleNotifier(), market_data=md)
        rt.watchdog_interval_s = 0.2
        task = asyncio.create_task(rt.run())
        for _ in range(200):                          # wait for the paper entry
            await asyncio.sleep(0.05)
            if rt.positions:
                state["stop_price"] = rt.positions["BTCUSDT"].mp.stop
                break
        assert state["stop_price"], "no paper entry"
        for _ in range(200):                          # wait for the stop exit
            await asyncio.sleep(0.05)
            if not rt.positions:
                break
        (tmp_path / "STOP-paper").write_text("stop")
        await asyncio.wait_for(task, 10)

    live = LiveState(Store(tmp_path / "paper.sqlite"))
    tr = live.trades()
    assert len(tr) == 1 and tr[0]["mode"] == "paper" and tr[0]["reason"] in ("stop", "trail_stop")
    st = json.loads((tmp_path / "status-paper.json").read_text())
    assert st["data_ok"] and "BTCUSDT" in st["watch"] and st["market_data"].startswith("live")
    assert (tmp_path / "heartbeat-paper").exists()
