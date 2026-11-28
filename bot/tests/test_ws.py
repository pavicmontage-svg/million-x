import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from mxbot.exchange.binance.signing import hmac_sha256_hex, ws_api_signature_payload
from mxbot.exchange.binance.ws import (FUTURES_USER_EVENTS, SpotUserDataStream, WsConnection, futures_market_url,
                                       futures_private_url, futures_public_url, unwrap)


def test_routed_urls():
    base = "wss://demo-fstream.binance.com"
    assert futures_market_url(base, ["btcusdt@kline_1m", "btcusdt@markPrice@1s"]) == \
        "wss://demo-fstream.binance.com/market/stream?streams=btcusdt@kline_1m/btcusdt@markPrice@1s"
    assert futures_public_url(base, ["btcusdt@depth20@500ms"]).endswith("/public/stream?streams=btcusdt@depth20@500ms")
    url = futures_private_url(base, "LK123")
    assert url.startswith(base + "/private/ws?listenKey=LK123&events=")
    for ev in ("ORDER_TRADE_UPDATE", "ACCOUNT_UPDATE", "ALGO_UPDATE", "CONDITIONAL_ORDER_TRIGGER_REJECT"):
        assert ev in url and ev in FUTURES_USER_EVENTS


async def test_reconnects_and_tracks_silence():
    connections = []

    async def handler(ws):
        connections.append(ws)
        await ws.send(json.dumps({"stream": "btcusdt@markPrice@1s", "data": {"e": "markPriceUpdate", "p": "1"}}))
        if len(connections) == 1:
            await ws.close()           # first connection drops -> client must reconnect
            return
        await ws.send(json.dumps({"stream": "btcusdt@kline_1m", "data": {"e": "kline", "k": {"x": True}}}))
        await asyncio.sleep(0.5)

    got = []
    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        conn = WsConnection(f"ws://127.0.0.1:{port}", lambda m: got.append(unwrap(m)), name="t",
                            max_backoff_s=0.2, proxy=None)
        task = asyncio.create_task(conn.run())
        for _ in range(100):
            if any(g.get("e") == "kline" for g in got):
                break
            await asyncio.sleep(0.05)
        silence = conn.stats.silent_for("btcusdt@kline_1m")
        conn.stop()
        await asyncio.wait_for(task, 5)
    assert silence < 2
    assert conn.stats.connects >= 2 and conn.stats.disconnects >= 1
    assert [g["e"] for g in got][:3] == ["markPriceUpdate", "markPriceUpdate", "kline"]
    assert conn.stats.silent_for("btcusdt@aggTrade") == float("inf")   # never received -> watchdog fires


async def test_spot_user_stream_subscribe_signature():
    seen = {}
    secret = "spot-secret"

    async def handler(ws):
        req = json.loads(await ws.recv())
        seen["req"] = req
        p = dict(req["params"])
        ok = p.pop("signature") == hmac_sha256_hex(secret, ws_api_signature_payload(p))
        await ws.send(json.dumps({"id": req["id"], "status": 200 if ok else 400,
                                  "result": {"subscriptionId": 0} if ok else None}))
        await ws.send(json.dumps({"subscriptionId": 0, "event": {"e": "executionReport", "X": "FILLED"}}))
        await asyncio.sleep(0.5)

    events = []
    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        s = SpotUserDataStream(f"ws://127.0.0.1:{port}", "spot-key", secret, events.append,
                               timestamp_ms=lambda: 1764316800000, proxy=None)
        task = asyncio.create_task(s.run())
        await asyncio.wait_for(s.subscribed.wait(), 5)
        for _ in range(50):
            if events:
                break
            await asyncio.sleep(0.05)
        s.stop()
        await asyncio.wait_for(task, 5)
    assert seen["req"]["method"] == "userDataStream.subscribe.signature"
    assert seen["req"]["params"]["apiKey"] == "spot-key"
    assert events == [{"e": "executionReport", "X": "FILLED"}]
