"""Strategy B decision functions and simulator on hand-made data."""
import numpy as np
import pytest

from mxbot.data.universe import b_candidates
from mxbot.strategies.funding_b import (DAY, HOUR, BParams, SymbolData, entry_reason, exit_reason,
                                        expected_funding, funding_stats, simulate, universe_reason)

P = BParams()


def test_round_trip_costs_and_cost_test_threshold():
    assert P.round_trip_costs == pytest.approx(2 * (0.001 + 0.0005) + 4 * 0.0005)      # 0.5 %
    # 72h average APR needed so that half of it over 14 days covers 1.5x the costs
    need = P.cost_cover * P.round_trip_costs / (P.decay * P.holding_days / 365) * 100
    assert need == pytest.approx(39.107, rel=1e-3)
    assert expected_funding(40, P) > 1.5 * P.round_trip_costs > expected_funding(38, P)


def test_funding_stats_interval_aware():
    t = np.array([0, 8, 16, 24, 28, 32, 36], dtype="int64") * HOUR        # 8h, then 4h interval
    r = np.array([1e-4, 1e-4, 1e-4, 1e-4, 2e-4, 2e-4, 2e-4])
    fs = funding_stats(t, r, 36 * HOUR)
    assert fs.interval_h == 4
    assert fs.last_apr == pytest.approx(2e-4 * 6 * 365 * 100)
    assert fs.avg24_apr == pytest.approx((1e-4 * 2 + 2e-4 * 3) * 365 * 100)   # settlements in (12h, 36h]
    assert fs.avg72_apr == pytest.approx(r.sum() / 3 * 365 * 100)


def test_universe_entry_exit_rules():
    assert universe_reason(perp_qv=60e6, spot_qv=20e6, listed_days=90, p=P) is None
    assert universe_reason(perp_qv=60e6, spot_qv=20e6, listed_days=30, p=P) == "listing_age"
    assert universe_reason(perp_qv=40e6, spot_qv=20e6, listed_days=90, p=P) == "perp_volume"
    fs = funding_stats(np.arange(10, dtype="int64") * 8 * HOUR, np.full(10, 0.0005), 72 * HOUR)   # 54.75 % APR
    assert entry_reason(fs, 100.0, 100.0, P) is None
    assert entry_reason(fs, 99.8, 100.0, P) == "perp_discount"
    low = funding_stats(np.arange(10, dtype="int64") * 8 * HOUR, np.full(10, 0.0003), 72 * HOUR)  # 32.9 % APR
    assert entry_reason(low, 100, 100, P) == "cost_test"
    assert exit_reason(fs, 10, P) is None                         # minimum hold 24h
    neg = funding_stats(np.arange(10, dtype="int64") * 8 * HOUR, np.full(10, -0.0001), 72 * HOUR)
    assert exit_reason(neg, 30, P) == "funding_low"


def test_candidates_exclude_stables_1000x_and_ac_symbols():
    perps = ["BTCUSDT", "XRPUSDT", "USDCUSDT", "1000PEPEUSDT", "DOGEUSDT", "XAUUSDT", "FOOUSDT"]
    spots = ["XRPUSDT", "USDCUSDT", "PEPEUSDT", "DOGEUSDT", "BTCUSDT"]
    assert b_candidates(perps, spots, {"BTCUSDT"}) == ["XRPUSDT", "DOGEUSDT"]


def _sym(rates, days=120, price=1.0, spike_at=None):
    n_h = days * 24
    h_t = np.arange(n_h, dtype="int64") * HOUR + 10 * DAY
    px = np.full(n_h, price)
    mh = px * 1.001
    if spike_at is not None:
        mh[spike_at:] = price * 1.25
        px[spike_at:] = price * 1.25
    ft = h_t[::8]
    fr = np.resize(np.asarray(rates, dtype=float), len(ft))
    day = np.arange(days, dtype="int64") * DAY + 10 * DAY
    return SymbolData("XUSDT", ft, fr, day, np.full(days, 100e6), day, np.full(days, 50e6), int(day[0]) - 100 * DAY,
                      int(day[-1]) + 500 * DAY, h_t, px, px, mh, h_t, px, px)


def test_simulation_collects_funding_and_pays_costs():
    d = _sym([0.0006])                                          # 65.7 % APR, flat prices
    res = simulate({"XUSDT": d}, P, capital=10_000, start_ms=int(d.funding_t[20]), end_ms=int(d.funding_t[-1]),
                   data_end_ms=int(d.funding_t[-1]))
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.notional == pytest.approx(800, rel=0.01)           # 8 % per symbol
    assert t.funding > 0 and t.basis_pnl < 0 and t.fees > 0     # slippage shows up as basis cost
    assert t.pnl_net == pytest.approx(t.funding + t.basis_pnl - t.fees)


def test_protective_stop_closes_short_leg():
    d = _sym([0.0006], spike_at=24 * 40)
    res = simulate({"XUSDT": d}, P, capital=10_000, start_ms=int(d.funding_t[20]), end_ms=int(d.funding_t[-1]),
                   data_end_ms=int(d.funding_t[-1]))
    assert res.trades[0].reason == "protective_stop"


def test_stop_check_never_looks_into_the_running_hour():
    d = _sym([0.0006], spike_at=24 * 40)
    ent = int(d.funding_t[20])
    res = simulate({"XUSDT": d}, P, capital=10_000, start_ms=ent, end_ms=int(d.funding_t[-1]),
                   data_end_ms=int(d.funding_t[-1]))
    t = res.trades[0]
    spike_ms = int(d.h_t[24 * 40])
    assert t.exit_ms == spike_ms + HOUR                     # detected only after the spike bar closed
    assert all(x.entry_ms >= y.exit_ms for x, y in zip(res.trades[1:], res.trades[:-1]))   # no overlap


def test_delisted_symbol_is_closed_without_further_events():
    a = _sym([0.0006], days=60)
    a.last_ms = int(a.day[-1]) + DAY                         # delisted at the end of its data
    other = _sym([0.0], days=120)
    other.symbol = "YUSDT"
    other.funding_t = other.funding_t + 1                    # keeps producing events
    res = simulate({"XUSDT": a, "YUSDT": other}, P, capital=10_000, start_ms=int(a.funding_t[20]),
                   end_ms=int(other.funding_t[-1]), data_end_ms=int(other.funding_t[-1]))
    x = [t for t in res.trades if t.symbol == "XUSDT"][0]
    assert x.reason == "delisting" and x.exit_ms <= a.last_ms - 7 * DAY + HOUR


def test_spot_delisting_also_ends_the_trade():
    a = _sym([0.0006], days=120)
    a.spot_last_ms = int(a.day[60])                          # spot stops trading on day 60, perp continues
    other = _sym([0.0], days=120)
    other.symbol = "YUSDT"
    other.funding_t = other.funding_t + 1
    res = simulate({"XUSDT": a, "YUSDT": other}, P, capital=10_000, start_ms=int(a.funding_t[20]),
                   end_ms=int(other.funding_t[-1]), data_end_ms=int(other.funding_t[-1]))
    xs = [t for t in res.trades if t.symbol == "XUSDT"]
    assert xs[0].reason == "delisting" and xs[0].exit_ms <= a.spot_last_ms - 7 * DAY + HOUR
    assert all(t.entry_ms < a.spot_last_ms - 7 * DAY for t in xs)   # no entries after the announcement
