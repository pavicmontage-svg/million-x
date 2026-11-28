import time
from decimal import Decimal

import httpx
import pytest

from fake_binance import KEY, SECRET, FakeBinance, Injected
from mxbot.exchange.base import Market, OrderResolution, Side
from mxbot.exchange.binance import parse
from mxbot.exchange.binance.futures import BinanceFutures
from mxbot.exchange.binance.http import BinanceHttp
from mxbot.exchange.binance.signing import encode_params, hmac_sha256_hex, ws_api_signature_payload
from mxbot.exchange.binance.spot import BinanceSpot
from mxbot.exchange.errors import (AlgoOrderRequired, ExchangeError, IpBanned, OrderWouldImmediatelyTrigger,
                                   RateLimited, ReduceOnlyRejected, RequestNotSent, ServiceUnavailable, Throttled,
                                   UnknownExecutionStatus)


def make(fake: FakeBinance, **kw) -> BinanceFutures:
    client = httpx.AsyncClient(transport=fake.transport())
    http = BinanceHttp("https://demo-fapi.binance.com", KEY, SECRET, client=client)
    http.time_offset_ms = fake.server_time - int(time.time() * 1000)  # align clocks with the fake
    return BinanceFutures(http, unknown_status_queries=kw.get("queries", 3), unknown_status_query_delay_s=0)


@pytest.fixture
def fake():
    return FakeBinance()


@pytest.fixture
def fut(fake):
    return make(fake)


# ---- signing ----------------------------------------------------------------------

def test_signature_matches_binance_documentation_example():
    # Example from the Binance API docs (HMAC SHA256 section).
    secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    query = ("symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1"
             "&recvWindow=5000&timestamp=1499827319559")
    assert hmac_sha256_hex(secret, query) == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"


def test_payload_is_percent_encoded_before_signing():
    q = encode_params({"symbols": '["BTCUSDT","ETHUSDT"]', "price": Decimal("0.10"), "flag": True,
                       "skip": None, "qty": 0.001})
    assert q == "symbols=%5B%22BTCUSDT%22%2C%22ETHUSDT%22%5D&price=0.1&flag=true&qty=0.001"


def test_ws_api_payload_sorted_and_unencoded():
    assert ws_api_signature_payload({"timestamp": 2, "apiKey": "k", "signature": "x", "recvWindow": 5000}) == \
        "apiKey=k&recvWindow=5000&timestamp=2"


async def test_signed_request_accepted_by_fake(fake, fut):
    r = await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxt-1")
    assert r.resolution is OrderResolution.PLACED and r.order.executed_qty == Decimal("0.002")


async def test_wrong_secret_rejected(fake):
    client = httpx.AsyncClient(transport=fake.transport())
    http = BinanceHttp("https://x", KEY, "wrong", client=client)
    fut = BinanceFutures(http)
    with pytest.raises(ExchangeError) as e:
        await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxt-1")
    assert e.value.code == -1022


async def test_timestamp_outside_window_resyncs_once(fake, fut):
    fut.http.time_offset_ms -= 60_000
    r = await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxt-ts")
    assert r.resolution is OrderResolution.PLACED
    assert fake.count("GET", "/fapi/v1/time") == 1


# ---- lost responses: never resend blindly -------------------------------------------

async def test_503_unknown_but_executed_is_found_not_resent(fake, fut):
    fake.add_injection("POST", "/fapi/v1/order", Injected(
        503, {"code": -1000, "msg": "Unknown error, please check your request or try again later."}, execute=True))
    r = await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxb-A-BTC-1")
    assert r.resolution is OrderResolution.PLACED and r.order.client_id == "mxb-A-BTC-1"
    assert fake.count("POST", "/fapi/v1/order") == 1          # exactly one submission
    assert fake.positions["BTCUSDT"] == Decimal("0.002")      # position not doubled


async def test_read_timeout_not_executed_reports_not_found(fake, fut):
    fake.add_injection("POST", "/fapi/v1/order", Injected(exc=httpx.ReadTimeout))
    r = await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxb-A-BTC-2")
    assert r.resolution is OrderResolution.NOT_FOUND
    assert fake.count("POST", "/fapi/v1/order") == 1 and fake.count("GET", "/fapi/v1/order") == 3


async def test_timeout_and_failing_lookups_is_unresolved(fake, fut):
    fake.add_injection("POST", "/fapi/v1/order", Injected(exc=httpx.ReadTimeout, execute=True))
    fake.add_injection("GET", "/fapi/v1/order", Injected(exc=httpx.ConnectError), times=3)
    r = await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxb-A-BTC-3")
    assert r.resolution is OrderResolution.UNRESOLVED   # caller must reconcile the position


async def test_connect_error_means_request_not_sent(fake, fut):
    fake.add_injection("POST", "/fapi/v1/order", Injected(exc=httpx.ConnectError))
    with pytest.raises(RequestNotSent):
        await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxb-A-BTC-4")


async def test_503_service_unavailable_is_definite_failure(fake, fut):
    fake.add_injection("POST", "/fapi/v1/order", Injected(503, "Service Unavailable."))
    with pytest.raises(ServiceUnavailable):
        await fut.place_order("BTCUSDT", Side.BUY, "MARKET", Decimal("0.002"), "mxb-x")


# ---- algo stops -----------------------------------------------------------------------

async def test_stop_is_algo_reduce_only_with_quantity_and_mark_price(fake, fut):
    fake.positions["BTCUSDT"] = Decimal("0.002")
    a = await fut.place_stop_market("BTCUSDT", Side.SELL, Decimal("0.002"), Decimal("48000"), "mxb-stop-1")
    assert a.status == "NEW" and a.reduce_only and not a.close_position
    _, _, p = [c for c in fake.calls if c[1] == "/fapi/v1/algoOrder"][-1]
    assert p["algoType"] == "CONDITIONAL" and p["type"] == "STOP_MARKET"
    assert p["workingType"] == "MARK_PRICE" and p["priceProtect"] == "FALSE" and p["reduceOnly"] == "true"
    assert "closePosition" not in p and p["quantity"] == "0.002"


async def test_stop_errors_are_typed(fake, fut):
    with pytest.raises(OrderWouldImmediatelyTrigger):                      # -2021
        await fut.place_stop_market("BTCUSDT", Side.SELL, Decimal("0.002"), Decimal("51000"), "mxb-s2")
    fake.add_injection("POST", "/fapi/v1/algoOrder", Injected(400, {"code": -1008, "msg": "Request throttled"}))
    with pytest.raises(Throttled):                                         # -1008 -> treated as stop failure
        await fut.place_stop_market("BTCUSDT", Side.SELL, Decimal("0.002"), Decimal("48000"), "mxb-s3")
    fake.add_injection("POST", "/fapi/v1/algoOrder", Injected(400, {"code": -2022, "msg": "ReduceOnly Order is rejected."}))
    with pytest.raises(ReduceOnlyRejected):
        await fut.place_stop_market("BTCUSDT", Side.SELL, Decimal("0.002"), Decimal("48000"), "mxb-s4")


async def test_stop_on_order_endpoint_needs_algo_api(fake, fut):
    with pytest.raises(AlgoOrderRequired):
        await fut.place_order("BTCUSDT", Side.SELL, "STOP_MARKET", Decimal("0.002"), "mxb-old")


async def test_algo_lost_response_is_looked_up(fake, fut):
    fake.add_injection("POST", "/fapi/v1/algoOrder", Injected(exc=httpx.ReadTimeout, execute=True))
    a = await fut.place_stop_market("BTCUSDT", Side.SELL, Decimal("0.002"), Decimal("48000"), "mxb-s5")
    assert a.client_algo_id == "mxb-s5" and fake.count("POST", "/fapi/v1/algoOrder") == 1
    fake.add_injection("POST", "/fapi/v1/algoOrder", Injected(exc=httpx.ReadTimeout))
    with pytest.raises(UnknownExecutionStatus):   # not confirmed -> caller closes the position
        await fut.place_stop_market("BTCUSDT", Side.SELL, Decimal("0.002"), Decimal("48000"), "mxb-s6")


async def test_reduce_only_exit_when_flat_is_rejected(fake, fut):
    with pytest.raises(ReduceOnlyRejected):
        await fut.place_order("BTCUSDT", Side.SELL, "MARKET", Decimal("0.002"), "mxb-exit", reduce_only=True)


async def test_open_algo_and_cancel(fake, fut):
    await fut.place_stop_market("BTCUSDT", Side.SELL, Decimal("0.002"), Decimal("48000"), "mxb-s7")
    assert [a.client_algo_id for a in await fut.open_algo_orders("BTCUSDT")] == ["mxb-s7"]
    await fut.cancel_algo_order("mxb-s7")
    assert await fut.open_algo_orders("BTCUSDT") == []


# ---- rate limits, misc -------------------------------------------------------------------

async def test_429_and_418(fake, fut):
    fake.add_injection("GET", "/fapi/v1/time", Injected(429, {"code": -1003, "msg": "Too many requests"}))
    fake.headers["Retry-After"] = "7"
    with pytest.raises(RateLimited) as e:
        await fut.sync_time()
    assert e.value.retry_after_s == 7
    fake.add_injection("GET", "/fapi/v1/time", Injected(418, {"code": -1003, "msg": "banned"}))
    with pytest.raises(IpBanned):
        await fut.sync_time()
    assert fut.http.usage.consecutive_errors == 2
    await fut.sync_time()
    assert fut.http.usage.consecutive_errors == 0


async def test_weight_header_triggers_pause(fake, fut, monkeypatch):
    slept = []

    async def fake_sleep(s):
        slept.append(s)
    monkeypatch.setattr("mxbot.exchange.binance.http.asyncio.sleep", fake_sleep)
    fut.http.usage.weight_limit_1m = 2400
    fake.headers["X-MBX-USED-WEIGHT-1M"] = "2300"
    await fut.sync_time()               # learns 2300/2400 from the header
    assert fut.http.usage.used_weight_1m == 2300 and not slept
    await fut.sync_time()               # above 80 % -> waits for the next minute window
    assert slept and 0 < slept[0] <= 61


async def test_position_risk_falls_back_to_v2(fake, fut):
    fake.position_risk_v3 = False
    fake.positions["ETHUSDT"] = Decimal("-1")
    pos = await fut.positions()
    assert fut.position_risk_version == "v2" and pos[0].amount == Decimal("-1") and pos[0].leverage == 3
    assert pos[0].liquidation_price == Decimal("30000")


async def test_margin_type_no_change_is_ok(fake, fut):
    await fut.set_isolated("BTCUSDT")   # fake answers -4046 'No need to change'


async def test_income_pages_by_time(fake, fut):
    fake.income_rows = [{"time": 1000 + i, "income": "0.1", "incomeType": "FUNDING_FEE"} for i in range(2500)]
    rows = await fut.income(0, 10_000)
    assert len(rows) == 2500 and all("page" not in c[2] for c in fake.calls if c[1] == "/fapi/v1/income")


async def test_spot_expired_market_order_is_visible(fake):
    client = httpx.AsyncClient(transport=fake.transport())
    http = BinanceHttp("https://demo-api.binance.com", KEY, SECRET, client=client, time_path="/api/v3/time")
    http.time_offset_ms = fake.server_time - int(time.time() * 1000)
    spot = BinanceSpot(http)
    r = await spot.place_order("ETHUSDT", Side.BUY, "MARKET", Decimal("0.01"), "mxb-B-leg")
    assert r.order.status == "EXPIRED" and r.order.expiry_reason == "PRICE_RANGE" and r.order.market == Market.SPOT
