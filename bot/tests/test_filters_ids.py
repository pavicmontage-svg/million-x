from decimal import Decimal

import pytest

from mxbot.exchange.base import Market
from mxbot.exchange.binance import parse
from mxbot.exchange.filters import (check_order, round_initial_stop, round_price, round_qty_down, round_qty_up,
                                    step_lcm)
from mxbot.exchange.ids import BOT_PREFIX, is_bot_id, is_valid_client_id, make_client_id

BTC_PERP = {
    "symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "underlyingType": "COIN",
    "baseAsset": "BTC", "quoteAsset": "USDT", "onboardDate": 1569398400000,
    "filters": [
        {"filterType": "PRICE_FILTER", "minPrice": "261.10", "maxPrice": "809484", "tickSize": "0.10"},
        {"filterType": "LOT_SIZE", "stepSize": "0.001", "maxQty": "1000", "minQty": "0.001"},
        {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "maxQty": "120", "minQty": "0.001"},
        {"filterType": "MIN_NOTIONAL", "notional": "100"},
    ],
}


def info(**over):
    raw = {**BTC_PERP, **over}
    return parse.symbol_info(raw, Market.FUTURES)


def test_qty_rounding_is_down_and_exact():
    assert round_qty_down("0.0019999", "0.001") == Decimal("0.001")
    assert round_qty_down(1.23456, "0.01") == Decimal("1.23")
    assert round_qty_down(17, "10") == Decimal("10")
    assert round_qty_up("0.0011", "0.001") == Decimal("0.002")


def test_price_rounding_modes():
    assert round_price("50000.07", "0.10", "down") == Decimal("50000.0")
    assert round_price("50000.01", "0.10", "up") == Decimal("50000.1")
    assert round_price("50000.05", "0.10") == Decimal("50000.1")
    # initial stop rounds away from the entry: long down, short up
    assert round_initial_stop("48000.07", "0.10", long=True) == Decimal("48000.0")
    assert round_initial_stop("52000.01", "0.10", long=False) == Decimal("52000.1")


def test_common_step_for_two_markets():
    assert step_lcm("0.001", "0.0001") == Decimal("0.001")
    assert step_lcm("0.01", "0.004") == Decimal("0.02")
    assert step_lcm("1", "0.1") == Decimal("1")


def test_check_order_filters():
    i = info()
    assert check_order(i, Decimal("0.002"), None, market_order=True, reference_price=Decimal("60000")) == []
    probs = check_order(i, Decimal("0.0015"), None, market_order=True, reference_price=Decimal("60000"))
    assert any("step" in p for p in probs)
    probs = check_order(i, Decimal("0.001"), None, market_order=True, reference_price=Decimal("60000"))
    assert any("min notional" in p for p in probs)
    assert any("above max" in p for p in check_order(i, Decimal("121"), None, market_order=True,
                                                     reference_price=Decimal("1")))
    assert any("tick" in p for p in check_order(i, Decimal("0.01"), Decimal("60000.05"), market_order=False))


@pytest.mark.parametrize("over,ok", [
    ({}, True),
    ({"contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"}, False),
    ({"underlyingType": "INDEX"}, False),
    ({"contractType": "CURRENT_QUARTER"}, False),
    ({"status": "SETTLING"}, False),
    ({"quoteAsset": "USDC"}, False),
])
def test_universe_whitelist(over, ok):
    assert parse.is_whitelisted_perp(info(**over), ["PERPETUAL"], ["COIN"]) is ok


def test_client_ids():
    a = make_client_id(BOT_PREFIX, "A", "BTCUSDT", 1764316800000, "entry")
    assert a == make_client_id(BOT_PREFIX, "A", "BTCUSDT", 1764316800000, "entry")
    assert is_valid_client_id(a) and is_bot_id(a) and len(a) <= 36
    long = make_client_id(BOT_PREFIX, "B", "1000SATSUSDT", 1764316800000, "perp", "slice3", "retry")
    assert len(long) <= 36 and is_valid_client_id(long) and is_bot_id(long)
    assert make_client_id(BOT_PREFIX, "A", "BTC/USDT x") == "mxb-A-BTCUSDTx"
