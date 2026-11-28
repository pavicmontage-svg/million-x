import json
import logging
from decimal import Decimal

import httpx
import pytest

from mxbot.exchange.base import AlgoOrder, Market, Order, Position, Side
from mxbot.monitoring.notify import ConsoleNotifier, MultiNotifier, TelegramNotifier
from mxbot.runtime.preflight import find_foreign, startup_gate
from mxbot.storage import Store

D = Decimal


def pos(sym, amt):
    return Position(sym, D(amt), D("100"), D("100"), D("50"), D(0), D("10"))


def order(sym, cid, market=Market.FUTURES):
    return Order(sym, market, "1", cid, Side.BUY, "LIMIT", "NEW", D("1"), D(0), D(0))


def algo(sym, cid):
    return AlgoOrder(sym, "9", cid, Side.SELL, "STOP_MARKET", "NEW", D("90"), D("1"), True, False, "MARK_PRICE")


def test_store_migrates_once_and_records(tmp_path):
    p = tmp_path / "s.sqlite"
    s = Store(p)
    assert s.schema_version == 1
    s.record_order("mxb-A-BTC-1", market="futures", symbol="BTCUSDT", strategy="A", purpose="entry",
                   side="BUY", type="MARKET", qty=D("0.002"))
    s.update_order("mxb-A-BTC-1", "FILLED", exchange_id="123")
    s.open_owned_position("futures", "BTCUSDT", "A")
    s.audit("signal", {"x": 1}, symbol="BTCUSDT")
    s.close()
    s2 = Store(p)                       # reopen: no re-migration, data kept
    assert s2.schema_version == 1
    assert s2.order("mxb-A-BTC-1")["status"] == "FILLED"
    assert s2.owned_client_ids() == {"mxb-A-BTC-1"}
    assert s2.owned_open_positions() == {("futures", "BTCUSDT"): "A"}
    assert s2.audit_rows("signal")[0]["data"] == {"x": 1}
    s2.close_owned_position("futures", "BTCUSDT")
    assert s2.owned_open_positions() == {}


def test_find_foreign_classifies_everything():
    fa = find_foreign(
        positions=[pos("BTCUSDT", "0.01"), pos("ETHUSDT", "-1"), pos("SOLUSDT", "0")],
        futures_orders=[order("BTCUSDT", "mxb-A-BTC-1"), order("XRPUSDT", "web_abc")],
        futures_algo_orders=[algo("ETHUSDT", "mxb-old-stop")],
        spot_orders=[order("BNBUSDT", "mxt-test-1", Market.SPOT)],
        owned_client_ids={"mxb-A-BTC-1"}, owned_positions={("futures", "BTCUSDT")})
    assert not fa.clean
    assert [p.symbol for p in fa.futures_positions] == ["ETHUSDT"]   # SOL flat, BTC owned
    assert [o.client_id for o in fa.futures_orders] == ["web_abc"]
    text = fa.summary()
    assert "NE trguje" in text and "nema u bazi bota" in text and "integracijskog testa" in text


def test_clean_account():
    fa = find_foreign(positions=[], futures_orders=[], futures_algo_orders=[], spot_orders=[],
                      owned_client_ids=set(), owned_positions=set())
    assert fa.clean and "čist" in fa.summary()


class _Fut:
    def __init__(self, fail=False):
        self.fail = fail

    async def positions(self):
        if self.fail:
            raise RuntimeError("network down")
        return [pos("ETHUSDT", "2")]

    async def open_orders(self):
        return []

    async def open_algo_orders(self):
        return []


class _Spot:
    async def open_orders(self):
        return []


async def test_startup_gate_blocks_and_alerts(tmp_path):
    store, console = Store(tmp_path / "s.sqlite"), ConsoleNotifier()
    fa = await startup_gate(_Fut(), _Spot(), store, MultiNotifier([console]))
    assert not fa.clean and console.sent and console.sent[0][0] == "warning"
    assert store.audit_rows("startup_foreign_check")[0]["data"]["clean"] is False


async def test_startup_gate_check_failure_also_blocks(tmp_path):
    fa = await startup_gate(_Fut(fail=True), _Spot(), Store(tmp_path / "s.sqlite"), ConsoleNotifier())
    assert not fa.clean and "network down" in fa.summary()


async def test_telegram_notifier_success_and_failure(caplog):
    token = "123456:SECRET-TOKEN-VALUE"
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        if len(sent) == 1:
            return httpx.Response(200, json={"ok": True, "result": {}})
        return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})

    tg = TelegramNotifier(token, "42", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                          min_interval_s=0)
    assert await tg.send("Test poruka", "warning") is True
    assert sent[0]["chat_id"] == "42" and "Test poruka" in sent[0]["text"]
    with caplog.at_level(logging.ERROR, logger="mxbot.notify"):
        assert await tg.send("druga") is False
    assert "chat not found" in tg.last_error
    assert token not in caplog.text
