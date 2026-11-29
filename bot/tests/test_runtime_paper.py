"""End-to-end wiring of the live runtime in paper mode on synthetic data."""
import numpy as np
import pytest

from mxbot.config import Secrets, load_settings
from mxbot.exchange.base import Market, SymbolInfo
from mxbot.live.paper import PaperExecutor
from mxbot.live.runtime import BotRuntime, depth_slippage_bps
from mxbot.monitoring.notify import ConsoleNotifier
from mxbot.risk import CostModel, GovernorConfig, RiskGovernor
from mxbot.storage import Store
from mxbot.storage.db import LiveState
from mxbot.strategies import trend_a
from decimal import Decimal as D

H4 = 4 * 3_600_000


def synthetic_breakout(n=2700, seed=1):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(0.0015 + rng.normal(0, 0.006, n)))
    c[-1] = c[-21:-1].max() * 1.02                       # close above the 20-bar high
    h = c * (1 + rng.uniform(0.001, 0.006, n))
    l = c * (1 - rng.uniform(0.001, 0.006, n))
    h[-1] = c[-1] * 1.001
    o = np.concatenate([[c[0]], c[:-1]])
    v = rng.uniform(900, 1100, n)
    v[-1] = 2000
    t = np.arange(n, dtype="int64") * H4 + 1_600_000_000_000
    return t, o, h, l, c, v


class FakeMD:
    async def premium_index(self, symbol=None):
        return {"lastFundingRate": "0.0001", "markPrice": "1"}

    async def funding_rate_history(self, symbol, limit=3, **k):
        return [{"fundingTime": 0, "fundingRate": "0.0001"}, {"fundingTime": 8 * 3_600_000, "fundingRate": "0.0001"}]

    async def symbols(self, refresh=False):
        return {"BTCUSDT": SymbolInfo("BTCUSDT", Market.FUTURES, "BTC", "USDT", "TRADING", D("0.1"), D("0.001"),
                                      D("0.001"), D("1000"), D("0.001"), D("0.001"), D("120"), D("5"))}

    async def depth(self, symbol, limit=100):
        return {"bids": [["99.99", "1000000"]], "asks": [["100.01", "1000000"]]}


def test_depth_slippage():
    book = {"bids": [["99", "1"]], "asks": [["101", "1"], ["102", "1"]]}
    assert depth_slippage_bps(book, 1, 1) == pytest.approx(100)          # 101 vs mid 100
    assert depth_slippage_bps(book, 1, 2) == pytest.approx(150)
    assert depth_slippage_bps(book, 1, 5) == float("inf")


async def test_paper_runtime_enters_on_signal_and_exits_on_stop(tmp_path):
    t, o, h, l, c, v = synthetic_breakout()
    s = load_settings(overrides={"general": {"data_dir": str(tmp_path)},
                                 "strategy_a": {"enabled": True, "symbols": ["BTCUSDT"]}})
    p = trend_a.AParams.from_settings(s)
    sig, f = trend_a.signals("BTCUSDT", h, l, c, v, p)
    assert len(c) - 1 in sig, f.counts                      # the synthetic series ends with an A long signal
    rt = BotRuntime(s, Secrets(), "paper", notifier=ConsoleNotifier())
    rt.store = Store(tmp_path / "paper.sqlite")
    rt.live = LiveState(rt.store)
    rt.md = FakeMD()
    rt.costs = {"BTCUSDT": CostModel(0.0005, 0.0002, 0.0002)}
    rt.exec = PaperExecutor(rt.store, rt.notify, rt.costs, 10_000)
    rt.gov = RiskGovernor(GovernorConfig.from_settings(s), 10_000, int(t[-1]))
    rt.exec.on_trade = lambda st, pnl: rt.gov.on_trade_closed(st, pnl, int(t[-1]))
    rt.data_ok = True
    buf = rt.buffers["BTCUSDT"]
    for k in range(len(c)):
        buf.add(int(t[k]), o[k], h[k], l[k], c[k], v[k])
    # the mark price arrives through the market stream (as live), not by setting it directly
    await rt._on_market({"stream": "btcusdt@markPrice@1s",
                         "data": {"e": "markPriceUpdate", "s": "BTCUSDT", "p": str(float(c[-1]))}})
    await rt.on_bar_close("BTCUSDT")
    lp = rt.positions.get("BTCUSDT")
    assert lp is not None and lp.mp.side == 1
    w = rt.watch["BTCUSDT"]                                  # what the app shows under "Što bot prati"
    assert w["regime"] == "TREND_UP" and w["close"] == pytest.approx(float(c[-1])) and w["to_long_breakout_pct"] is not None
    risk_cash = lp.mp.initial_risk_cash
    assert risk_cash == pytest.approx(5_000 * 0.004, rel=0.02)   # 0.4 % of min(capital, capital_cap=5000)
    # the market falls through the stop -> paper stop exit, governor informed
    await rt._on_market({"stream": "btcusdt@markPrice@1s",
                         "data": {"e": "markPriceUpdate", "s": "BTCUSDT", "p": str(lp.mp.stop * 0.99)}})
    assert "BTCUSDT" not in rt.positions
    tr = rt.live.trades()
    assert len(tr) == 1 and tr[0]["r"] < -0.9 and rt.gov.loss_streak.get("A") == 1


async def test_runtime_blocks_entries_when_data_stale(tmp_path):
    t, o, h, l, c, v = synthetic_breakout()
    s = load_settings(overrides={"general": {"data_dir": str(tmp_path)},
                                 "strategy_a": {"enabled": True, "symbols": ["BTCUSDT"]}})
    rt = BotRuntime(s, Secrets(), "paper", notifier=ConsoleNotifier())
    rt.store = Store(tmp_path / "paper.sqlite")
    rt.live = LiveState(rt.store)
    rt.md = FakeMD()
    rt.costs = {"BTCUSDT": CostModel(0.0005, 0.0002, 0.0002)}
    rt.exec = PaperExecutor(rt.store, rt.notify, rt.costs, 10_000)
    rt.gov = RiskGovernor(GovernorConfig.from_settings(s), 10_000, int(t[-1]))
    rt.data_ok = False
    for k in range(len(c)):
        rt.buffers["BTCUSDT"].add(int(t[k]), o[k], h[k], l[k], c[k], v[k])
    rt.marks["BTCUSDT"] = rt.exec.marks["BTCUSDT"] = float(c[-1])
    await rt.on_bar_close("BTCUSDT")
    assert not rt.positions
    assert rt.store.audit_rows("signal")[0]["data"]["blocked"] == "market data not fresh"


def test_runtime_refuses_disabled_strategies_b_c(tmp_path):
    s = load_settings(overrides={"strategy_c": {"enabled": True}})
    with pytest.raises(RuntimeError):
        BotRuntime(s, Secrets(), "paper")
    with pytest.raises(ValueError):
        BotRuntime(load_settings(), Secrets(), "live")
