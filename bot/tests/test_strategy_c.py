"""Strategy C definitions on hand-made candles (spec 12)."""
import numpy as np
import pytest

from mxbot.regime import RANGE, TREND_UP
from mxbot.strategies.vwap_c import M1, M15, CFeatures, CParams, features, signals, vwap_at_15m_closes

DAY = 86_400_000
H = 3_600_000
T0 = 1_767_225_600_000       # 2026-01-01 00:00 UTC (a Thursday)


def test_4h_regime_joined_by_close_time_not_open_time():
    t4 = np.array([T0, T0 + 4 * H], dtype="int64")
    close4 = t4 + 4 * H
    reg4 = np.array([1, 2])
    t15 = np.array([T0 + 3 * H + 45 * 60_000, T0 + 4 * H, T0 + 7 * H + 45 * 60_000], dtype="int64")
    n1 = int((t15[-1] + M15 - T0) // M1)
    t1 = T0 + np.arange(n1, dtype="int64") * M1
    ones = np.ones(n1)
    f = features(t15, ones[:3], ones[:3], ones[:3], ones[:3], t1, ones, ones, ones, ones, reg4, close4, CParams())
    # 15m closing 04:00 sees the 4h bar that closed at 04:00; 15m closing 04:15 must NOT see the
    # 04:00-08:00 bar (it closes at 08:00) -> still regime 1; 15m closing 08:00 sees regime 2
    assert list(f.regime) == [1, 1, 2]


def test_vwap_from_1m_at_15m_close_and_completeness():
    n = 30
    TM = T0 + 4 * DAY                     # Monday 2026-01-05: the weekly VWAP anchor
    t1 = TM + np.arange(n, dtype="int64") * M1
    p = np.arange(100.0, 100.0 + n)
    v = np.ones(n)
    t15 = np.array([TM, TM + M15], dtype="int64")
    vw, sg, wv, ok = vwap_at_15m_closes(t1, p, p, p, v, t15)
    assert vw[0] == pytest.approx(p[:15].mean()) and vw[1] == pytest.approx(p[:30].mean())
    assert sg[0] == pytest.approx(p[:15].std())
    assert ok.all()
    # data starting on a Thursday: the weekly VWAP since Monday is incomplete -> no signals
    _, _, _, ok_thu = vwap_at_15m_closes(t1 - 4 * DAY, p, p, p, v, t15 - 4 * DAY)
    assert not ok_thu.any()
    t1_gap = np.delete(t1, 5)                                     # one missing minute -> incomplete
    _, _, _, ok2 = vwap_at_15m_closes(t1_gap, np.delete(p, 5), np.delete(p, 5), np.delete(p, 5), np.delete(v, 5), t15)
    assert not ok2.any()


def _feat(n, regime=TREND_UP, sigma=1.0):
    return CFeatures(vwap=np.full(n, 100.0), sigma=np.full(n, sigma), wvwap=np.full(n, 99.0),
                     complete=np.ones(n, bool), atr=np.full(n, 0.5), vol_avg=np.full(n, 10.0),
                     regime=np.full(n, regime), minute_of_day=np.full(n, 120), day=np.zeros(n, dtype="int64"))


def _run(bars, f, **kw):
    o = np.array([b[0] for b in bars], float)
    h = np.array([b[1] for b in bars], float)
    l = np.array([b[2] for b in bars], float)
    c = np.array([b[3] for b in bars], float)
    v = np.array([b[4] for b in bars], float)
    p = CParams(**kw)
    return signals("BTCUSDT", np.arange(len(bars)), o, h, l, c, v, f, p), f.counts


def test_c1_pullback_confirmation_and_stop():
    bars = [(100.5, 101.2, 100.4, 101.0, 12),    # close above VWAP -> armed
            (101.0, 101.0, 99.6, 99.8, 5),       # low touches VWAP, close below VWAP but above -1 sigma (99)
            (99.8, 100.8, 99.7, 100.5, 20)]      # close above VWAP with volume >= average -> signal
    sig, _ = _run(bars, _feat(3), c2_enabled=False)
    s = sig[2][0]
    assert s.strategy == "C1" and s.side == 1
    assert s.structure_stop == pytest.approx(99.6 - 0.3 * 0.5)    # lowest pullback low - 0.3 ATR
    assert s.stop_for(100.5) == pytest.approx(99.45)              # also >= 1 ATR away (100.5 - 0.5 = 100.0)


def test_c1_touch_bar_itself_can_confirm():
    bars = [(100.5, 101.2, 100.4, 101.0, 12), (101.0, 101.3, 99.9, 100.6, 15)]
    sig, _ = _run(bars, _feat(2), c2_enabled=False)
    assert 1 in sig


def test_c1_close_below_minus_one_sigma_invalidates():
    bars = [(100.5, 101.2, 100.4, 101.0, 12),
            (101.0, 101.0, 98.5, 98.9, 5),       # pullback bar closes below -1 sigma (99) -> setup dead
            (98.9, 100.8, 98.8, 100.5, 20)]
    sig, _ = _run(bars, _feat(3), c2_enabled=False)
    assert 2 not in sig


def test_c1_setup_expires_after_8_bars():
    bars = [(100.5, 101.2, 100.4, 101.0, 12), (101.0, 101.0, 99.6, 99.8, 5)]
    bars += [(99.8, 99.95, 99.5, 99.7, 5)] * 8                    # 8 more bars below VWAP, no confirmation
    bars += [(99.7, 100.8, 99.6, 100.5, 20)]                      # 9 bars after the touch -> too late
    sig, _ = _run(bars, _feat(len(bars)), c2_enabled=False)
    assert (len(bars) - 1) not in sig


def test_c1_needs_trend_and_weekly_vwap_filter_counts():
    bars = [(100.5, 101.2, 100.4, 101.0, 12), (101.0, 101.0, 99.6, 99.8, 5), (99.8, 100.8, 99.7, 100.5, 20)]
    f = _feat(3, regime=RANGE)
    sig, counts = _run(bars, f, c2_enabled=False)
    assert not sig and counts["C1"]["removed_regime"] == 1


def test_c2_rejection_and_trend_day_filter():
    # close above +2 sigma (102), next close back below -> short signal
    bars = [(101.5, 102.6, 101.4, 102.5, 10), (102.5, 102.7, 101.2, 101.5, 10)]
    sig, _ = _run(bars, _feat(2, regime=RANGE), c1_enabled=False)
    s = sig[1][0]
    assert s.strategy == "C2" and s.side == -1 and s.target_price == 100.0
    assert s.structure_stop == pytest.approx(102.7 + 0.3 * 0.5)
    # a "trend day": 7 consecutive closes above +2 sigma earlier the same day removes the signal
    trend = [(102.5, 103.0, 102.2, 102.8, 10)] * 7 + bars
    sig, counts = _run(trend, _feat(len(trend), regime=RANGE), c1_enabled=False)
    assert (len(trend) - 1) not in sig and counts["C2"]["removed_trend_day"] >= 1


def test_no_entries_first_hour_and_after_22():
    bars = [(100.5, 101.2, 100.4, 101.0, 12), (101.0, 101.3, 99.9, 100.6, 15)]
    f = _feat(2)
    f.minute_of_day[:] = 30
    sig, counts = _run(bars, f, c2_enabled=False)
    assert not sig and counts["C1"]["removed_time_window"] == 1
    f.minute_of_day[:] = 22 * 60
    sig, _ = _run(bars, f, c2_enabled=False)
    assert not sig
