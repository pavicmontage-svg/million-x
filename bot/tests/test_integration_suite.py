"""Runs the whole demo integration suite against an in-process fake Binance (REST + WS),
so every code path is exercised before the owner runs it on the real demo account."""
import asyncio
import json
from decimal import Decimal

import httpx
import pytest
from websockets.asyncio.server import serve

from fake_binance import KEY, SECRET, FakeBinance
from mxbot.config import Secrets, load_settings
from mxbot.exchange.binance import BinanceClients
from mxbot.exchange.binance.futures import BinanceFutures
from mxbot.exchange.binance.http import BinanceHttp
from mxbot.exchange.binance.spot import BinanceSpot
from mxbot.integration.demo_suite import DemoSuite, SuiteOptions
from mxbot.storage import Store


def perp(sym, ct="PERPETUAL", ut="COIN", quote="USDT"):
    return {"symbol": sym, "status": "TRADING", "contractType": ct, "underlyingType": ut, "baseAsset": sym[:-4],
            "quoteAsset": quote, "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.10", "minPrice": "1", "maxPrice": "1000000"},
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
                {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "120"},
                {"filterType": "MIN_NOTIONAL", "notional": "100"}]}


class FullFake(FakeBinance):
    def __init__(self):
        super().__init__()
        self.private_q: asyncio.Queue = asyncio.Queue()
        self.spot_q: asyncio.Queue = asyncio.Queue()
        self.max_stops = 10
        info = {"rateLimits": [{"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1,
                                "limit": 2400}],
                "symbols": [perp("BTCUSDT"), perp("ETHUSDT"), perp("SOLUSDT"),
                            perp("TSLAUSDT", "TRADIFI_PERPETUAL", "EQUITY"), perp("BTCDOMUSDT", ut="INDEX")]}
        spot_info = {"symbols": [{"symbol": "BTCUSDT", "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT",
                                  "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                                              {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001",
                                               "maxQty": "9000"},
                                              {"filterType": "NOTIONAL", "minNotional": "5",
                                               "applyMinToMarket": True}]}]}
        r = self.extra_routes
        r[("GET", "/fapi/v1/exchangeInfo")] = lambda p: info
        r[("GET", "/fapi/v3/account")] = lambda p: {"assets": [{"asset": "USDT", "walletBalance": "5000",
                                                                "marginBalance": "5000", "availableBalance": "4900",
                                                                "unrealizedProfit": "0"}]}
        r[("GET", "/fapi/v1/positionSide/dual")] = lambda p: {"dualSidePosition": False}
        r[("GET", "/fapi/v1/multiAssetsMargin")] = lambda p: {"multiAssetsMargin": False}
        r[("GET", "/fapi/v1/commissionRate")] = lambda p: {"symbol": p["symbol"], "makerCommissionRate": "0.0002",
                                                           "takerCommissionRate": "0.0005"}
        r[("GET", "/api/v3/account/commission")] = lambda p: {"standardCommission": {"maker": "0.001",
                                                                                     "taker": "0.001"},
                                                              "discount": {"enabledForAccount": True}}
        r[("GET", "/fapi/v1/openOrders")] = lambda p: []
        r[("GET", "/api/v3/openOrders")] = lambda p: []
        r[("GET", "/fapi/v1/fundingInfo")] = lambda p: [{"symbol": "XUSDT", "fundingIntervalHours": 4}]
        r[("GET", "/fapi/v1/premiumIndex")] = lambda p: {"symbol": p.get("symbol"), "markPrice": str(self.mark_price),
                                                         "lastFundingRate": "0.0001", "nextFundingTime": 1}
        r[("GET", "/fapi/v1/fundingRate")] = lambda p: [{"symbol": "BTCUSDT", "fundingTime": t * 28_800_000,
                                                         "fundingRate": "0.0001", "markPrice": "1"} for t in range(5)]
        r[("POST", "/fapi/v1/listenKey")] = lambda p: {"listenKey": "LK" + "a" * 30}
        r[("PUT", "/fapi/v1/listenKey")] = lambda p: {}
        r[("POST", "/fapi/v1/leverage")] = lambda p: {"symbol": p["symbol"], "leverage": int(p["leverage"])}
        r[("GET", "/fapi/v1/symbolConfig")] = lambda p: [{"symbol": p["symbol"], "marginType": "ISOLATED",
                                                          "leverage": 3}]
        r[("DELETE", "/fapi/v1/allOpenOrders")] = lambda p: {"code": 200, "msg": "ok"}
        r[("DELETE", "/fapi/v1/algoOpenOrders")] = self._del_all_algo
        r[("GET", "/api/v3/account")] = lambda p: {"balances": [{"asset": "USDT", "free": "10000", "locked": "0"},
                                                                {"asset": "BTC", "free": "1", "locked": "0"}]}
        r[("GET", "/api/v3/exchangeInfo")] = lambda p: spot_info
        r[("GET", "/api/v3/ticker/price")] = lambda p: {"symbol": p["symbol"], "price": "50000"}
        r[("POST", "/api/v3/order")] = self._spot_filled

    def _new_order(self, p):
        resp = super()._new_order(p)
        if resp.status_code == 200:
            self.private_q.put_nowait({"e": "ORDER_TRADE_UPDATE", "o": {"c": p["newClientOrderId"], "X": "FILLED"}})
            self.private_q.put_nowait({"e": "ACCOUNT_UPDATE", "a": {"P": []}})
            if self.positions[p["symbol"]] == 0:        # like Binance: stops die with the position
                for a in self.algo.values():
                    if a["symbol"] == p["symbol"] and a["algoStatus"] == "NEW":
                        a["algoStatus"] = "EXPIRED"
        return resp

    def _new_algo(self, p):
        if sum(1 for a in self.algo.values() if a["symbol"] == p["symbol"] and a["algoStatus"] == "NEW") >= self.max_stops:
            return self._err(400, -4045, "Reach max stop order limit.")
        resp = super()._new_algo(p)
        if resp.status_code == 200:
            self.private_q.put_nowait({"e": "ALGO_UPDATE", "o": {"caid": p["clientAlgoId"], "X": "NEW"}})
        return resp

    def _del_all_algo(self, p):
        for a in self.algo.values():
            if a["symbol"] == p["symbol"] and a["algoStatus"] == "NEW":
                a["algoStatus"] = "CANCELED"
        return {"code": 200, "msg": "ok"}

    def _spot_filled(self, p):
        o = {"symbol": p["symbol"], "orderId": next(self._ids), "clientOrderId": p["newClientOrderId"],
             "side": p["side"], "type": "MARKET", "status": "FILLED", "origQty": p["quantity"],
             "executedQty": p["quantity"], "cummulativeQuoteQty": str(Decimal(p["quantity"]) * 50000),
             "fills": [{"price": "50000", "qty": p["quantity"], "commission": "0.00000010", "commissionAsset": "BTC"}]}
        self.orders[p["newClientOrderId"]] = o
        self.spot_q.put_nowait({"e": "executionReport", "c": p["newClientOrderId"], "X": "FILLED"})
        return o


async def _pump(ws, q: asyncio.Queue) -> None:
    """Forward queued events until the client disconnects (never block server shutdown)."""
    while ws.state.name == "OPEN":
        try:
            ev = await asyncio.wait_for(q.get(), 0.2)
        except asyncio.TimeoutError:
            continue
        await ws.send(json.dumps(ev))


async def _idle(ws) -> None:
    while ws.state.name == "OPEN":
        await asyncio.sleep(0.1)


async def ws_server(fake: FullFake):
    async def handler(ws):
        path = ws.request.path
        if path.startswith("/market/"):
            await ws.send(json.dumps({"stream": "btcusdt@markPrice@1s", "data": {"e": "markPriceUpdate", "p": "50000"}}))
            await ws.send(json.dumps({"stream": "btcusdt@kline_1m", "data": {"e": "kline", "k": {"x": True}}}))
            await _idle(ws)
        elif path.startswith("/public/"):
            await ws.send(json.dumps({"stream": "btcusdt@depth20@500ms", "data": {"e": "depthUpdate"}}))
            await _idle(ws)
        elif path.startswith("/private/"):
            assert "ALGO_UPDATE" in path and "listenKey=" in path
            await _pump(ws, fake.private_q)
        elif path.startswith("/ws-api/v3"):
            req = json.loads(await ws.recv())
            await ws.send(json.dumps({"id": req["id"], "status": 200, "result": {"subscriptionId": 0}}))
            wrapped: asyncio.Queue = asyncio.Queue()

            async def wrap():
                while ws.state.name == "OPEN":
                    try:
                        ev = await asyncio.wait_for(fake.spot_q.get(), 0.2)
                    except asyncio.TimeoutError:
                        continue
                    await ws.send(json.dumps({"subscriptionId": 0, "event": ev}))
            await wrap()
        else:                       # unrouted legacy URLs: connection works, no market data
            await _idle(ws)
    return serve(handler, "127.0.0.1", 0)


async def test_full_demo_suite_against_fake(tmp_path, monkeypatch):
    fake = FullFake()
    async with await ws_server(fake) as server:
        port = server.sockets[0].getsockname()[1]
        settings = load_settings(overrides={
            "general": {"data_dir": str(tmp_path), "report_dir": str(tmp_path / "r")},
            "exchange": {"demo": {"futures_rest": "https://demo-fapi.binance.com",
                                  "futures_ws": f"ws://127.0.0.1:{port}",
                                  "spot_rest": "https://demo-api.binance.com",
                                  "spot_ws_api": f"ws://127.0.0.1:{port}/ws-api/v3",
                                  "spot_ws_stream": f"ws://127.0.0.1:{port}",
                                  "sapi_rest": "https://demo-api.binance.com"}}})

        def http(base, tp):
            h = BinanceHttp(base, KEY, SECRET, client=httpx.AsyncClient(transport=fake.transport()), time_path=tp)
            return h
        fh, sh = http("https://demo-fapi.binance.com", "/fapi/v1/time"), http("https://demo-api.binance.com",
                                                                                "/api/v3/time")
        clients = BinanceClients(BinanceFutures(fh, unknown_status_query_delay_s=0),
                                 BinanceSpot(sh, sh, unknown_status_query_delay_s=0))
        import time as _t
        fake.server_time = int(_t.time() * 1000)
        opts = SuiteOptions(orders=True, spot_orders=True, transfer=True, compare_live_exchange_info=False,
                            market_ws_timeout_s=5, probe_wait_s=0.3, settle_s=0.1)
        secrets = Secrets(demo_api_key=KEY, demo_api_secret=SECRET)
        suite = DemoSuite(settings, secrets, opts, store=Store(tmp_path / "it.sqlite"), clients=clients)
        report = await asyncio.wait_for(suite.run(), 60)

    by = {(c.section, c.name): c for c in report.checks}
    statuses = {k: v.status for k, v in by.items()}
    assert not report.aborted, report.aborted
    fails = {k: by[k].detail for k, s in statuses.items() if s == "FAIL"}
    assert fails == {}, fails
    assert statuses[("Simboli i whitelist", "TradFi isključeni")] == "PASS"
    assert statuses[("Strane pozicije i nalozi", "provjera pri pokretanju")] == "PASS"
    assert statuses[("WebSocket tržišni podaci", "routed /market (kline 1m + markPrice)")] == "PASS"
    assert statuses[("Nalozi (futures demo)", "market ulaz")] == "PASS"
    assert statuses[("Nalozi (futures demo)", "ALGO_UPDATE za stop (routed)")] == "PASS"
    assert statuses[("Nalozi (futures demo)", "zamjena stopa: postavi-pa-otkaži")] == "PASS"
    assert "prihvaćeno 10 aktivnih" in by[("Nalozi (futures demo)", "-4045 limit stopova")].detail
    assert statuses[("Nalozi (futures demo)", "-2021 (stop iznad cijene za long)")] == "PASS"
    assert statuses[("Nalozi (futures demo)", "-2022 (reduceOnly bez pozicije)")] == "PASS"
    assert "EXPIRED" in by[("Nalozi (futures demo)", "stop nakon zatvaranja pozicije")].detail
    assert statuses[("Spot demo", "executionReport preko WS API")] == "PASS"
    assert statuses[("Wallet / transfer", "universal transfer spot <-> futures")] == "WARN"   # 404 on fake
    assert statuses[("Čišćenje", "BTCUSDT: pozicija 0 i nema naloga")] == "PASS"
    assert fake.positions["BTCUSDT"] == 0
    j, m = report.save(tmp_path / "r")
    assert "Nalozi (futures demo)" in m.read_text()


async def test_suite_refuses_live_endpoints_and_missing_keys(tmp_path):
    s = load_settings(overrides={"exchange": {"demo": {"futures_rest": "https://fapi.binance.com",
                                                       "futures_ws": "wss://x", "spot_rest": "https://api.binance.com",
                                                       "spot_ws_api": "wss://x", "spot_ws_stream": "wss://x",
                                                       "sapi_rest": "https://api.binance.com"}}})
    r = await DemoSuite(s, Secrets(demo_api_key="k", demo_api_secret="s"), SuiteOptions(orders=True)).run()
    assert "DEMO" in r.aborted and not r.checks
    r2 = await DemoSuite(load_settings(), Secrets(), SuiteOptions()).run()
    assert "BINANCE_DEMO_API_KEY" in r2.aborted
