import logging
import math
import random
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from regime_bot import backtest as bt  # noqa: E402
from regime_bot.config import Config  # noqa: E402

H = 3_600_000
LOG = logging.getLogger("bt-test")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False
SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "HYPEUSDT", "SUIUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "ARBUSDT", "WLDUSDT"]


def synth_world(hours=24 * 400, seed=11):
    """Sintetičko tržište: BTC s bull/bear razdobljima, altovi koreliraju s BTC-om."""
    rnd = random.Random(seed)
    t0 = 1_700_000_000_000 // H * H
    regimes = []
    drift = 0.0
    for i in range(hours):
        if i % (24 * 45) == 0:
            drift = rnd.choice([0.0004, -0.0004, 0.0, 0.0002, -0.0003])
        regimes.append(drift)
    btc_ret = [regimes[i] + rnd.gauss(0, 0.006) for i in range(hours)]
    series, funding = {}, {}
    for k, sym in enumerate(SYMS):
        beta = 1.0 if sym == "BTCUSDT" else rnd.uniform(1.1, 1.8)
        p = 50000.0 if sym == "BTCUSDT" else rnd.uniform(0.5, 200)
        t, o, h, l, c, v = [], [], [], [], [], []
        start_i = 0 if k < 8 else 24 * 30 * k // 4          # neki coinovi "listani" kasnije
        for i in range(start_i, hours):
            op = p
            r = btc_ret[i] * beta + rnd.gauss(0, 0.004 if sym == "BTCUSDT" else 0.007)
            p = max(1e-6, p * math.exp(r))
            hi = max(op, p) * (1 + abs(rnd.gauss(0, 0.002)))
            lo = min(op, p) * (1 - abs(rnd.gauss(0, 0.002)))
            t.append(t0 + i * H); o.append(op); h.append(hi); l.append(lo); c.append(p); v.append(rnd.uniform(1, 3))
        series[sym] = bt.Series(sym, t, o, h, l, c, v)
        ft = [x for x in range(t[0], t[-1], 8 * H)]
        funding[sym] = bt.FundingSeries(ft, [rnd.gauss(0.0001, 0.0002) for _ in ft], 8.0)
    return series, funding, t0, t0 + hours * H


class TestBacktest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.series, cls.funding, cls.t0, cls.t_end = synth_world()
        cls.cfg = Config()
        cls.start = cls.t0 + 60 * 24 * H                    # zagrijavanje

    def test_accounting_and_metrics(self):
        t = time.time()
        res = bt.simulate(self.series, self.funding, self.cfg, self.start, self.t_end)
        elapsed = time.time() - t
        self.assertLess(elapsed, 30, "simulacija 11 mjeseci × 10 coinova mora biti brza")
        self.assertGreater(len(res.trades), 20)
        total_net = sum(x.net for x in res.trades)
        self.assertAlmostEqual(res.curve[-1][1], self.cfg.backtest.initial_equity_usd + total_net, places=6)
        m = bt.metrics(res.trades, res.curve, res.initial, res.start, res.end)
        self.assertEqual(m["trades"], len(res.trades))
        self.assertAlmostEqual(m["net"], total_net, places=6)
        self.assertGreaterEqual(m["max_dd_pct"], 0)
        # nikad više od max_positions istovremeno
        events = sorted([(x.entry_t, 1) for x in res.trades] + [(x.exit_t, -1) for x in res.trades])
        open_n, peak = 0, 0
        for _, d in sorted(events, key=lambda e: (e[0], e[1])):
            open_n += d
            peak = max(peak, open_n)
        self.assertLessEqual(peak, self.cfg.risk.max_positions)
        # svaki stop-loss gubitak je otprilike -1R (gap i slippage dopušteni)
        for x in res.trades:
            if x.reason == "STOP":
                self.assertLess(x.r, -0.5)
                self.assertGreater(x.r, -3.0)
            self.assertLessEqual(x.qty * x.entry, self.cfg.risk.max_notional_usd * 1.01)
        phases = bt.by_phase(res, 3)
        self.assertEqual(len(phases), 3)
        self.assertEqual(sum(p["trades"] for p in phases), len(res.trades))

    def test_no_lookahead(self):
        """Tradeovi zatvoreni prije trenutka T ne smiju ovisiti o podacima nakon T."""
        cut = self.start + (self.t_end - self.start) // 2
        full = bt.simulate(self.series, self.funding, self.cfg, self.start, self.t_end)
        cut_series = {}
        for s, ser in self.series.items():
            n = sum(1 for x in ser.t if x < cut)
            # podatke nakon T zamijeni potpuno drugačijima
            rnd = random.Random(99)
            c = ser.c[:n] + [x * rnd.uniform(0.5, 1.5) for x in ser.c[n:]]
            h = ser.h[:n] + [x * 1.6 for x in ser.c[n:]]
            lo = ser.l[:n] + [x * 0.4 for x in ser.c[n:]]
            cut_series[s] = bt.Series(s, ser.t, ser.o[:n] + c[n:], h, lo, c, ser.v)
        alt = bt.simulate(cut_series, self.funding, self.cfg, self.start, self.t_end)
        before_full = [(x.symbol, x.entry_t, x.exit_t, round(x.net, 9)) for x in full.trades if x.exit_t <= cut]
        before_alt = [(x.symbol, x.entry_t, x.exit_t, round(x.net, 9)) for x in alt.trades if x.exit_t <= cut]
        self.assertEqual(before_full, before_alt)
        self.assertGreater(len(before_full), 5)

    def test_walk_forward_and_report(self):
        orig = bt.GRID
        bt.GRID = {"breakout_bars": (24, 48), "stop_atr_mult": (2.0,), "lock_pct": (65.0,)}
        try:
            wf = bt.walk_forward(self.series, self.funding, self.cfg, self.start, self.t_end, LOG)
        finally:
            bt.GRID = orig
        self.assertEqual(len(wf["steps"]), 2)
        for st in wf["steps"]:
            self.assertIn(st["params"][0], (24, 48))
        res = bt.simulate(self.series, self.funding, self.cfg, self.start, self.t_end)
        total = bt.metrics(res.trades, res.curve, res.initial, res.start, res.end)
        with tempfile.TemporaryDirectory() as d:
            path = bt.write_outputs(Path(d), res, total, bt.by_phase(res, 3), wf, self.cfg)
            html = path.read_text(encoding="utf-8")
            self.assertIn("<svg", html)
            self.assertIn("Walk-forward", html)
            self.assertTrue((Path(d) / "trades.csv").exists())

    def test_run_backtest_entrypoint(self):
        with tempfile.TemporaryDirectory() as d:
            out = bt.run_backtest(self.cfg, None, False, Path(d), Path(d), LOG,
                                  end_ms=self.t_end, data=(self.series, self.funding))
            self.assertTrue(out["report"].exists())


if __name__ == "__main__":
    unittest.main()
