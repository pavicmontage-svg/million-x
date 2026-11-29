"""Phase 2 accuracy tests on hand-computed examples."""
import math

import numpy as np
import pytest

from mxbot.backtest.engine import Backtest, BacktestConfig, EntrySignal, Stream
from mxbot.backtest.metrics import acceptance, bootstrap_drawdowns, max_drawdown, summarize
from mxbot.indicators import (adx, anchored_vwap, atr, ema, rolling_max_prev, rolling_mean_prev,
                              rolling_percentile_rank_prev, true_range, wilder)
from mxbot.regime import NEUTRAL, TREND_DOWN, TREND_UP, classify
from mxbot.risk import (CostModel, GovernorConfig, OpenRisk, PortfolioLimits, RiskGovernor, annualized_funding_pct,
                        check_portfolio, cost_fraction_of_r, funding_paid_apr, position_size, reward_risk)
from mxbot.strategies.exits import ExitRules, ManagedPosition, on_bar_close, on_funding

H = 3_600_000


# ---- indicators ---------------------------------------------------------------------

def test_ema_and_wilder_by_hand():
    assert np.allclose(ema([1, 2, 3, 4, 5], 3)[2:], [2, 3, 4])
    assert np.isnan(ema([1, 2, 3, 4, 5], 3)[:2]).all()
    w = wilder([1, 2, 3, 4, 5], 3)
    assert np.allclose(w[2:], [2, 8 / 3, 31 / 9])


def test_true_range_and_atr():
    assert np.allclose(true_range([10, 12, 11], [8, 9, 7], [9, 11, 8]), [2, 3, 4])
    assert np.allclose(atr([10, 12, 11], [8, 9, 7], [9, 11, 8], 2)[1:], [2.5, 3.25])


def test_donchian_and_volume_average_exclude_current_bar():
    assert np.allclose(rolling_max_prev([1, 3, 2, 5, 4], 2)[2:], [3, 3, 5])
    assert np.isnan(rolling_max_prev([1, 3, 2, 5, 4], 2)[:2]).all()
    assert np.allclose(rolling_mean_prev([1, 3, 2, 5, 4], 2)[2:], [2, 2.5, 3.5])
    assert rolling_percentile_rank_prev([1, 2, 3, 0], 3)[3] == 0
    assert rolling_percentile_rank_prev([1, 2, 3, 2.5], 3)[3] == pytest.approx(2 / 3)


def _adx_reference(h, l, c, n):
    """Independent loop implementation (Wilder 1978) to cross-check the vectorised one."""
    trs, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))

    def rma(x):
        out = [sum(x[:n]) / n]
        for v in x[n:]:
            out.append((out[-1] * (n - 1) + v) / n)
        return out
    a, p, m = rma(trs), rma(pdm), rma(mdm)
    dx = [100 * abs(pp / aa - mm / aa) / (pp / aa + mm / aa) for pp, mm, aa in zip(p, m, a)]
    return rma(dx)[-1]


def test_adx_matches_reference_and_behaves():
    rng = np.random.default_rng(1)
    c = 100 + np.cumsum(rng.normal(0, 1, 300))
    h, l = c + rng.uniform(0.1, 1, 300), c - rng.uniform(0.1, 1, 300)
    assert adx(h, l, c, 14)[-1] == pytest.approx(_adx_reference(list(h), list(l), list(c), 14), rel=1e-9)
    t = np.arange(200.0)
    assert adx(t + 1, t - 1, t, 14)[-1] > 90                       # perfect trend
    osc = 100 + np.sin(np.arange(200) * 2.5)
    assert adx(osc + 0.5, osc - 0.5, osc, 14)[-1] < 25            # chop


def test_vwap_and_sigma_by_hand_with_daily_reset():
    p = np.array([10.0, 20.0, 30.0])
    v, s = anchored_vwap(p, p, p, [1, 3, 2], [0, 0, 1])
    assert v[1] == pytest.approx(17.5) and s[1] == pytest.approx(math.sqrt(18.75))
    assert v[0] == 10 and s[0] == 0 and v[2] == 30 and s[2] == 0     # reset on the new anchor


def test_regime_classification():
    n = 400
    up = np.linspace(100, 300, n)
    r = classify(up + 1, up - 1, up)
    assert (r[:199] == NEUTRAL).all() and r[-1] == TREND_UP
    dn = up[::-1]
    assert classify(dn + 1, dn - 1, dn)[-1] == TREND_DOWN


# ---- risk rules --------------------------------------------------------------------

CM = CostModel(taker=0.0005, maker=0.0002, slippage=0.0002, stop_slippage_mult=2)


def test_sizing_costs_rr_funding():
    assert position_size(10_000, 0.4, 100, 98) == pytest.approx(20)
    assert position_size(10_000, 0.4, 100, 98, step=0.3) == pytest.approx(19.8)
    assert position_size(10_000, 0.4, 100, 98, risk_multiplier=0.5) == pytest.approx(10)
    with pytest.raises(ValueError):
        position_size(10_000, 1.5, 100, 98)
    assert CM.trade_costs_per_unit(100, 98) == pytest.approx(0.07 + 0.0882)
    assert cost_fraction_of_r(100, 98, CM) == pytest.approx(0.0791)
    assert reward_risk(100, 98, 104, CM) == pytest.approx((4 - 0.1582) / (2 + 0.1582))
    assert annualized_funding_pct(0.0001, 8) == pytest.approx(10.95)
    assert annualized_funding_pct(0.0001, 4) == pytest.approx(21.9)
    assert annualized_funding_pct(0.0001, 1) == pytest.approx(87.6)
    assert funding_paid_apr(-1, 0.0001, 8) == pytest.approx(-10.95)   # a short receives positive funding


def test_portfolio_limits():
    lim = PortfolioLimits()
    one = OpenRisk("A", "BTCUSDT", 1, 40, 1000)
    assert check_portfolio(OpenRisk("A", "ETHUSDT", 1, 40, 1000), [one], 10_000, lim) is None
    two = [one, OpenRisk("A", "ETHUSDT", 1, 40, 1000)]
    assert check_portfolio(OpenRisk("A", "SOLUSDT", 1, 40, 1000), two, 10_000, lim) == "correlation_limit"
    assert check_portfolio(OpenRisk("A", "SOLUSDT", -1, 40, 1000), two, 10_000, lim) is None   # other direction
    assert check_portfolio(OpenRisk("C1", "SOLUSDT", 1, 10, 4000), [], 10_000, lim) == "fat_finger"
    # with 0.9 % per direction the 2 % total can never bind (2 x 0.9 < 2); test it with a wider per-direction limit
    wide = PortfolioLimits(correlated_same_direction_pct=1.5)
    many = [OpenRisk("A", f"X{i}", (-1) ** i, 45, 100) for i in range(4)]
    assert check_portfolio(OpenRisk("A", "Y", -1, 25, 100), many, 10_000, wide) == "total_open_risk"


def test_governor_limits_and_restart():
    g = RiskGovernor(GovernorConfig(), 10_000, 0)
    assert g.on_equity(H, 9_850) == []                          # -1.5 %: below the 2 % limit
    assert g.on_equity(2 * H, 9_790)[0].kind == "daily_limit"
    assert g.entry_block_reason("A", "BTC", H) == "daily_limit"
    g.on_equity(86_400_000 + H, 9_850)                       # new UTC day
    assert g.entry_block_reason("A", "BTC", 86_400_000 + H) is None
    assert [e.kind for e in g.on_equity(2 * 86_400_000, 8_990)] == ["half_risk_on"]   # first mark of a day = day start
    assert g.risk_multiplier() == 0.5
    g.on_equity(3 * 86_400_000, 9_400)                       # -6 %: still halved
    assert g.risk_multiplier() == 0.5
    assert g.on_equity(4 * 86_400_000, 9_600)[0].kind == "half_risk_off"   # back above -5 %
    assert g.on_equity(5 * 86_400_000, 8_400)[-1].kind == "kill"
    assert g.entry_block_reason("A", "BTC", 5 * 86_400_000) == "kill_switch"
    g.reset_peak(8_400, 6 * 86_400_000)
    assert not g.killed and g.risk_multiplier() == 0.5 and g.restart_half_until == pytest.approx(8_820)
    g.on_equity(7 * 86_400_000, 8_830)
    assert g.risk_multiplier() == 1.0


def test_governor_streak_fees_entries_cashflow():
    g = RiskGovernor(GovernorConfig(), 10_000, 0)
    for _ in range(3):
        g.on_trade_closed("A", -10, H)
    assert g.entry_block_reason("A", "BTC", 2 * H) == "loss_streak_pause"
    assert g.entry_block_reason("C1", "BTC", 2 * H) is None
    assert g.entry_block_reason("A", "BTC", H + 25 * H) is None
    g.on_entry("A", "ETH"), g.on_entry("A", "ETH")
    assert g.entry_block_reason("A", "ETH", 26 * H) == "max_entries_per_day"
    g.on_fee(31, 26 * H, 10_000)
    assert g.entry_block_reason("C1", "SOL", 26 * H) == "fee_brake"
    g2 = RiskGovernor(GovernorConfig(), 10_000, 0)
    g2.cashflow(-2_000)                                      # withdrawal is not a loss
    assert g2.on_equity(H, 8_000) == [] and g2.drawdown_pct() == 0


# ---- exits ---------------------------------------------------------------------------

def _pos(**kw):
    d = dict(strategy="A", symbol="X", side=1, entry_price=100.0, entry_time=0, qty=10.0, stop=98.0,
             cost_per_unit=0.16)
    d.update(kw)
    return ManagedPosition(**d)


def test_breakeven_trailing_never_against_position():
    rules = ExitRules(breakeven_r=1.0, chandelier_k=3.0)
    p = _pos()
    acts = on_bar_close(p, rules, high=102.5, low=100, close=102.1, mark_close=102.1, atr_trail=1.0)
    assert acts[0].kind == "set_stop" and acts[0].price == pytest.approx(100.16)   # BE (chandelier 99.5 lower)
    p.stop = acts[0].price
    acts = on_bar_close(p, rules, high=106, low=103, close=105, mark_close=105, atr_trail=1.0)
    assert acts[0].price == pytest.approx(103)          # 106 - 3*1
    p.stop = acts[0].price
    assert on_bar_close(p, rules, high=104, low=101, close=102, mark_close=102, atr_trail=2.0) == []  # 106-6 < stop


def test_short_trailing_and_crossed_level():
    rules = ExitRules(breakeven_r=None, chandelier_k=2.0)
    p = _pos(side=-1, entry_price=100, stop=102)
    acts = on_bar_close(p, rules, high=100, low=96, close=97, mark_close=97, atr_trail=1.0)
    assert acts[0].price == pytest.approx(98)            # lowest 96 + 2
    p2 = _pos()
    acts = on_bar_close(p2, ExitRules(breakeven_r=1.0), high=103, low=99, close=102.05, mark_close=100.1)
    assert acts == [] or acts[0].kind == "exit"
    p3 = _pos()
    acts = on_bar_close(p3, ExitRules(breakeven_r=1.0), high=103, low=99, close=102.2, mark_close=100.2)
    assert acts[0].kind == "exit" and acts[0].reason == "stop_crossed"   # BE 100.16 not below mark-buffer


def test_time_stop_first_n_bars_only():
    rules = ExitRules(breakeven_r=None, time_stop_bars=3)
    p = _pos()
    assert on_bar_close(p, rules, high=101, low=99, close=100.5, mark_close=100.5) == []
    assert on_bar_close(p, rules, high=101, low=99, close=100.2, mark_close=100.2) == []
    assert on_bar_close(p, rules, high=101, low=99, close=99.9, mark_close=99.9)[0].reason == "time_stop"
    p = _pos()
    on_bar_close(p, rules, high=101.5, low=99, close=101.0, mark_close=101.0)     # +0.5R -> disarmed for good
    for _ in range(10):
        assert on_bar_close(p, rules, high=101, low=99, close=99.5, mark_close=99.5) == []


def test_funding_exit_two_settlements():
    rules = ExitRules()
    p = _pos()
    assert on_funding(p, rules, 120) == []
    assert on_funding(p, rules, 120)[0].reason == "funding_exit"
    p = _pos()
    on_funding(p, rules, 120), on_funding(p, rules, 50)
    assert on_funding(p, rules, 120) == []


# ---- engine ----------------------------------------------------------------------------

def _stream(bars, signals, cost=CostModel(0, 0, 0, 2), tf=4 * H):
    o, h, l, c = (np.array([b[k] for b in bars], dtype=float) for k in range(4))
    t = np.arange(len(bars), dtype="int64") * tf + 1_600_000_000_000
    st = Stream("A", "X", tf, t, o, h, l, c, o, h, l, c, signals=signals, cost=cost)
    return st


def _sig(i=0, **kw):
    d = dict(strategy="A", symbol="X", side=1, index=i, ref_price=100.0, atr=1.0, risk_pct=0.4,
             rules=ExitRules(breakeven_r=1.0, partial_tp_r=2.0, partial_tp_fraction=0.5), max_cost_fraction=0.1,
             min_stop_atr=1.5, stop_atr_mult=2.0, target_r=2.0)
    d.update(kw)
    return EntrySignal(**d)


def test_engine_partial_tp_breakeven_then_stop_by_hand():
    bars = [(99, 100, 99, 100), (100, 101, 99.5, 100.5), (100.5, 104.5, 100, 104), (103, 103.5, 99.9, 100.5),
            (100, 100, 100, 100)]
    bt = Backtest([_stream(bars, {0: [_sig()]})], {}, BacktestConfig()).run()
    assert len(bt.trades) == 1
    t = bt.trades[0]
    # qty = 10000*0.4%/2 = 20; half at 104 (+40), rest stopped at breakeven 100 (0) -> +40 = +1R
    assert t.qty == pytest.approx(20) and t.pnl_net == pytest.approx(40) and t.r == pytest.approx(1.0)
    assert t.partial and t.reason == "trail_stop"


def test_engine_stop_wins_when_stop_and_target_in_same_bar():
    bars = [(99, 100, 99, 100), (100, 105, 97, 101), (101, 101, 101, 101)]
    t = Backtest([_stream(bars, {0: [_sig()]})], {}, BacktestConfig()).run().trades[0]
    assert t.pnl_net == pytest.approx(-40) and t.r == pytest.approx(-1) and not t.partial


def test_engine_gap_through_stop_fills_at_open_with_costs():
    cm = CostModel(taker=0.0005, maker=0.0002, slippage=0.0002, stop_slippage_mult=2)
    bars = [(99, 100, 99, 100), (100, 100.5, 99.5, 100), (95, 96, 94, 95), (95, 95, 95, 95)]
    t = Backtest([_stream(bars, {0: [_sig()]}, cost=cm)], {}, BacktestConfig()).run().trades[0]
    entry = 100 * 1.0002
    stop = entry - 2
    qty = 40 / 2
    exit_px = 95 * (1 - 0.0004)
    fees = entry * qty * 0.0005 + exit_px * qty * 0.0005
    assert stop > 95 and t.reason == "stop_gap"
    assert t.pnl_net == pytest.approx((exit_px - entry) * qty - fees)
    assert t.r < -2   # a gap can lose more than 1R (spec 7.2)


def test_engine_funding_is_charged_and_filter_blocks_entry():
    bars = [(99, 100, 99, 100)] + [(100, 100.4, 99.6, 100)] * 4
    st = _stream(bars, {0: [_sig()]})
    t0 = int(st.open_time[0])
    f_times = np.array([t0 + 4 * H * k for k in range(1, 5)], dtype="int64")
    bt = Backtest([st], {"X": (f_times, np.full(4, 0.0001))}, BacktestConfig()).run()
    t = bt.trades[0]
    assert t.funding == pytest.approx(20 * 100 * 0.0001 * 3, rel=0.01)   # 3 settlements while open
    st2 = _stream(bars, {1: [_sig(i=1)]})
    bt2 = Backtest([st2], {"X": (f_times, np.full(4, 0.003))}, BacktestConfig()).run()   # 328 % APR
    assert bt2.trades == [] and bt2.filters["A"]["funding_filter"] == 1


def test_engine_correlation_limit_and_ownership():
    bars = [(99, 100, 99, 100)] + [(100, 100.5, 99.5, 100)] * 3
    streams = []
    for k, sym in enumerate(["X", "Y", "Z"]):
        st = _stream(bars, {0: [_sig(symbol=sym)]})
        st.symbol = sym
        st.priority = k
        streams.append(st)
    bt = Backtest(streams, {}, BacktestConfig()).run()
    assert len(bt.trades) == 2 and bt.filters["A"]["correlation_limit"] == 1


def test_metrics_and_acceptance():
    assert max_drawdown(np.array([100, 120, 90, 130]))[0] == pytest.approx(0.25)
    mc = bootstrap_drawdowns([1, -1, 2, -1, 0.5] * 20, 0.4, sims=500)
    assert 0 < mc["max_dd_p50"] <= mc["max_dd_p95"]
    ok, why = acceptance({"trades": 10, "expectancy_r": 0.2, "profit_factor": 1.5, "max_dd_pct": 5}, min_trades=30)
    assert not ok and "premalo" in why[0]
    eq = [(i * 86_400_000, 100 + i) for i in range(10)]
    s = summarize([], eq, 100)
    assert s["return_pct"] == pytest.approx(9) and s["max_dd_pct"] == 0
