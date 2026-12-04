import json
import math
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from regime_bot import indicators as ind  # noqa: E402
from regime_bot.binance_client import BinanceAPIError, BinanceFutures, sign  # noqa: E402
from regime_bot.config import Config, ConfigError, load_config  # noqa: E402
from regime_bot.strategy import (BEAR, BULL, LONG, NEUTRAL, SHORT, compute_features, evaluate,  # noqa: E402
                                 initial_stop, next_stop, position_notional, regime_from, warmup_bars)
from regime_bot.util import fmt, round_step  # noqa: E402


def rand_series(n=600, seed=1):
    rnd = random.Random(seed)
    c, p = [], 100.0
    h, l, v = [], [], []
    for _ in range(n):
        o = p
        p = max(1.0, p * (1 + rnd.gauss(0, 0.01)))
        hi, lo = max(o, p) * (1 + abs(rnd.gauss(0, 0.003))), min(o, p) * (1 - abs(rnd.gauss(0, 0.003)))
        c.append(p); h.append(hi); l.append(lo); v.append(rnd.uniform(50, 150))
    return h, l, c, v


class TestUtil(unittest.TestCase):
    def test_round_step(self):
        self.assertEqual(fmt(round_step(1.23456, "0.001")), "1.234")
        self.assertEqual(fmt(round_step(1.23456, "0.001", "up")), "1.235")
        self.assertEqual(fmt(round_step(0.1 + 0.2, "0.1")), "0.3")
        self.assertEqual(fmt(round_step(1234.5, "1")), "1234")
        self.assertEqual(fmt(round_step(1234.5, "10")), "1230")
        self.assertEqual(fmt(round_step(63115.04, "0.10", "nearest")), "63115.0")
        self.assertEqual(fmt(round_step(0.000123456, "0.0000001")), "0.0001234")


class TestIndicators(unittest.TestCase):
    def setUp(self):
        self.h, self.l, self.c, self.v = rand_series()

    def test_rolling_prev_matches_bruteforce(self):
        for n in (1, 5, 48):
            mx, mn = ind.rolling_max_prev(self.h, n), ind.rolling_min_prev(self.l, n)
            for i in range(len(self.h)):
                if i < n:
                    self.assertIsNone(mx[i])
                else:
                    self.assertAlmostEqual(mx[i], max(self.h[i - n:i]))
                    self.assertAlmostEqual(mn[i], min(self.l[i - n:i]))

    def test_ema_sma_volume(self):
        e = ind.ema(self.c, 10)
        self.assertAlmostEqual(e[9], sum(self.c[:10]) / 10)
        k = 2 / 11
        self.assertAlmostEqual(e[10], self.c[10] * k + e[9] * (1 - k))
        s = ind.sma(self.c, 7)
        self.assertAlmostEqual(s[20], sum(self.c[14:21]) / 7)
        vr = ind.volume_ratio(self.v, 20)
        self.assertAlmostEqual(vr[50], self.v[50] / (sum(self.v[30:50]) / 20))

    def test_atr_wilder(self):
        a = ind.atr(self.h, self.l, self.c, 14)
        tr = ind.true_range(self.h, self.l, self.c)
        self.assertAlmostEqual(a[13], sum(tr[:14]) / 14)
        self.assertAlmostEqual(a[14], (a[13] * 13 + tr[14]) / 14)
        self.assertTrue(all(x > 0 for x in a[13:]))

    def test_momentum(self):
        a = ind.atr(self.h, self.l, self.c, 14)
        m = ind.momentum_z(self.c, a, 24)
        i = 100
        self.assertAlmostEqual(m[i], (self.c[i] - self.c[i - 24]) / (a[i] * math.sqrt(24)))


class TestStrategy(unittest.TestCase):
    def setUp(self):
        self.cfg = Config()

    def test_regime_hysteresis(self):
        rc = self.cfg.regime  # arm 7, disarm 3, bull 0
        self.assertEqual(regime_from(63115.0, 70248.31, NEUTRAL, rc).state, BEAR)   # -10.15 %
        r = regime_from(63115.0, 70248.31, NEUTRAL, rc)
        self.assertAlmostEqual(r.pct, (63115.0 / 70248.31 - 1) * 100)
        self.assertEqual(regime_from(95, 100, NEUTRAL, rc).state, NEUTRAL)           # -5 %, nije naoružan
        self.assertEqual(regime_from(95, 100, BEAR, rc).state, BEAR)                 # -5 %, ostaje BEAR
        self.assertEqual(regime_from(98, 100, BEAR, rc).state, NEUTRAL)              # -2 %, gasi se
        self.assertEqual(regime_from(101, 100, BEAR, rc).state, BULL)
        self.assertEqual(regime_from(100, None, BULL, rc).state, NEUTRAL)

    def _trend(self, up=True, n=400):
        c, h, l, v = [], [], [], []
        p = 100.0
        for i in range(n):
            drift = 0.0 if i < n - 40 else (0.004 if up else -0.004)
            p *= 1 + drift + (0.002 if i % 2 else -0.002) * (1 if up else -1)
            c.append(p); h.append(p * 1.003); l.append(p * 0.997); v.append(100.0)
        return h, l, c, v

    def test_evaluate_long_and_short(self):
        s, rc, fc = self.cfg.signals, self.cfg.regime, self.cfg.funding
        s.max_stretch_atr = 50.0
        h, l, c, v = self._trend(up=True)
        f = compute_features(h, l, c, v, s)
        i = len(c) - 1
        self.assertEqual(evaluate(f, c, i, BULL, 0.01, s, rc, fc).side, LONG)
        self.assertIsNone(evaluate(f, c, i, BEAR, 0.01, s, rc, fc).side)                 # long blokiran
        self.assertIsNone(evaluate(f, c, i, NEUTRAL, 0.01, s, rc, fc).side)
        dec = evaluate(f, c, i, BULL, 0.08, s, rc, fc)                                    # skup funding
        self.assertIsNone(dec.side)
        self.assertIn("funding", dec.status)
        h, l, c, v = self._trend(up=False)
        f = compute_features(h, l, c, v, s)
        self.assertEqual(evaluate(f, c, i, BEAR, -0.01, s, rc, fc).side, SHORT)
        self.assertIsNone(evaluate(f, c, i, BULL, -0.01, s, rc, fc).side)
        self.assertIsNone(evaluate(f, c, i, BEAR, -0.08, s, rc, fc).side)                 # shortovi preplaćeni
        self.assertEqual(evaluate(f, c, 10, BEAR, 0.0, s, rc, fc).status, "zagrijavanje")

    def test_stretch_filter(self):
        s, rc, fc = self.cfg.signals, self.cfg.regime, self.cfg.funding
        s.max_stretch_atr = 0.5
        h, l, c, v = self._trend(up=True)
        f = compute_features(h, l, c, v, s)
        dec = evaluate(f, c, len(c) - 1, BULL, 0.0, s, rc, fc)
        self.assertIsNone(dec.side)
        self.assertIn("prerastegnut", dec.status)

    def test_initial_stop_and_size(self):
        r = self.cfg.risk
        stop, dist = initial_stop(LONG, 100.0, 0.1, r)       # 2*0.1 = 0.2 % -> min 0.8 %
        self.assertAlmostEqual(dist, 0.8)
        self.assertAlmostEqual(stop, 99.2)
        stop, dist = initial_stop(SHORT, 100.0, 5.0, r)      # 10 % -> max 6 %
        self.assertAlmostEqual(dist, 6.0)
        self.assertAlmostEqual(stop, 106.0)
        n, _ = position_notional(2.0, r, 5.0)                # 0.5/0.02 = 25 -> cap 15
        self.assertAlmostEqual(n, 15.0)
        n, _ = position_notional(5.0, r, 5.0)                # 0.5/0.05 = 10
        self.assertAlmostEqual(n, 10.0)
        n, why = position_notional(2.0, r, 100.0)            # BTC min 100 USDT
        self.assertEqual(n, 0.0)
        self.assertIn("100", why)
        n, _ = position_notional(2.0, r, 5.0, canary_notional=6.0)
        self.assertAlmostEqual(n, 6.0)

    def test_next_stop_never_loosens_and_locks(self):
        dc = self.cfg.defense
        entry, init = 100.0, 98.0                            # 1R = 2
        u = next_stop(LONG, entry, init, init, 101.0, 0.5, dc, "custom", 65, 0.05)
        self.assertEqual(u.tag, "")                          # +0.5R: ništa
        u = next_stop(LONG, entry, init, init, 102.0, 0.5, dc, "custom", 65, 0.05)
        self.assertEqual(u.tag, "LOCK65")                    # +1R: lock 65 % = 101.3 > BE 100.1
        self.assertAlmostEqual(u.stop, 101.3)
        u2 = next_stop(LONG, entry, init, u.stop, 102.0, 0.5, dc, "halfway", 65, 0.05)
        self.assertEqual(u2.stop, u.stop)                    # labaviji mod ne smije olabaviti stop
        u3 = next_stop(LONG, entry, init, u.stop, 110.0, 0.5, dc, "gentle", 65, 0.05)
        self.assertEqual(u3.tag, "TRAIL")
        self.assertAlmostEqual(u3.stop, 108.5)               # 110 - 3*0.5
        u4 = next_stop(LONG, entry, init, init, 102.0, 0.5, dc, "gentle", 65, 0.05)
        self.assertEqual(u4.tag, "BE")
        self.assertAlmostEqual(u4.stop, 100.1)
        # short zrcalno
        u = next_stop(SHORT, 100.0, 102.0, 102.0, 96.0, 0.5, dc, "custom", 80, 0.05)
        self.assertAlmostEqual(u.stop, 100 - 0.8 * 4)
        self.assertEqual(u.tag, "LOCK80")
        u = next_stop(SHORT, 100.0, 102.0, 102.0, 96.0, 0.5, dc, "tight", 65, 0.05)
        self.assertAlmostEqual(u.stop, 96.0 + 1.5 * 0.5)
        # nasumično: stop se nikad ne pomiče protiv pozicije
        rnd = random.Random(3)
        for _ in range(2000):
            side = rnd.choice([LONG, SHORT])
            e = 100.0
            ist = e - 2 if side == LONG else e + 2
            cur = ist
            peak = e
            for _ in range(30):
                peak = max(peak, e + rnd.uniform(-3, 12)) if side == LONG else min(peak, e - rnd.uniform(-3, 12))
                mode = rnd.choice(["gentle", "tight", "halfway", "custom"])
                u = next_stop(side, e, ist, cur, peak, rnd.uniform(0.1, 2), dc, mode, rnd.uniform(25, 90), 0.05)
                if side == LONG:
                    self.assertGreaterEqual(u.stop, cur)
                    self.assertLessEqual(u.stop, peak)
                else:
                    self.assertLessEqual(u.stop, cur)
                    self.assertGreaterEqual(u.stop, peak)
                cur = u.stop

    def test_warmup(self):
        self.assertGreaterEqual(warmup_bars(self.cfg.signals), 150)


class TestConfig(unittest.TestCase):
    def test_example_config_and_validation(self):
        root = Path(__file__).resolve().parents[1]
        cfg, warnings = load_config(root / "config.example.toml")
        self.assertEqual(warnings, [])
        self.assertEqual(len(cfg.bot.symbols), 10)
        bad = root / "tests" / "_bad.toml"
        bad.write_text('[defense]\nlock_pct = 95\n', encoding="utf-8")
        try:
            with self.assertRaises(ConfigError):
                load_config(bad)
            bad.write_text('[risk]\nleverage = "pet"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(bad)
        finally:
            bad.unlink()


class FakeResp:
    def __init__(self, body: bytes, headers=None):
        self.body, self.headers = body, headers or {}

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestClient(unittest.TestCase):
    SECRET = "2b5eb11e18796d12d88f13dc27dbbd02c2cc51ff7059765ed9821957d82bb4d9"

    def test_signature_matches_binance_docs(self):
        q = ("symbol=BTCUSDT&side=BUY&type=LIMIT&quantity=1&price=9000&timeInForce=GTC"
             "&recvWindow=5000&timestamp=1591702613943")
        self.assertEqual(sign(self.SECRET, q), "3c661234138461fcc7a7d8746c6558c9842d4e10870d2ecbedf7777cad694af9")

    def test_signed_request_url(self):
        c = BinanceFutures("https://demo-fapi.binance.com", "KEY", self.SECRET)
        seen = {}

        def fake_urlopen(req, timeout=10):
            seen["url"], seen["method"], seen["headers"] = req.full_url, req.get_method(), dict(req.header_items())
            return FakeResp(b'{"orderId": 1}')

        with mock.patch("urllib.request.urlopen", fake_urlopen), mock.patch("time.time", return_value=1591702613.943):
            c.new_order(symbol="BTCUSDT", side="BUY", type="LIMIT", quantity="1", price="9000", timeInForce="GTC")
        self.assertEqual(seen["method"], "POST")
        self.assertTrue(seen["url"].startswith("https://demo-fapi.binance.com/fapi/v1/order?"))
        self.assertTrue(seen["url"].endswith("signature=3c661234138461fcc7a7d8746c6558c9842d4e10870d2ecbedf7777cad694af9"))
        self.assertEqual(seen["headers"].get("X-mbx-apikey"), "KEY")

    def test_algo_order_params_and_cancel_fallback(self):
        c = BinanceFutures("https://fapi.binance.com", "KEY", self.SECRET)
        calls = []

        def fake_urlopen(req, timeout=10):
            calls.append((req.get_method(), req.full_url))
            if req.get_method() == "DELETE" and "algoId=" in req.full_url:
                import io
                import urllib.error
                raise urllib.error.HTTPError(req.full_url, 400, "bad", {},
                                             io.BytesIO(b'{"code":-1102,"msg":"Mandatory parameter \'algoid\' was not sent"}'))
            return FakeResp(json.dumps({"algoId": 77}).encode())

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            c.new_algo_order(symbol="SOLUSDT", side="SELL", type="STOP_MARKET", quantity="0.1",
                             triggerPrice="140.5", reduceOnly=True, workingType="MARK_PRICE")
            c.cancel_algo_order(77)
        m, url = calls[0]
        self.assertEqual(m, "POST")
        self.assertIn("/fapi/v1/algoOrder?", url)
        for part in ("algoType=CONDITIONAL", "type=STOP_MARKET", "triggerPrice=140.5", "reduceOnly=true",
                     "workingType=MARK_PRICE"):
            self.assertIn(part, url)
        self.assertNotIn("stopPrice", url)
        self.assertEqual([x[0] for x in calls[1:]], ["DELETE", "DELETE"])
        self.assertIn("algoid=77", calls[2][1])

    def test_api_error_parsing(self):
        c = BinanceFutures("https://fapi.binance.com", "KEY", self.SECRET)

        def fake_urlopen(req, timeout=10):
            import io
            import urllib.error
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {},
                                         io.BytesIO(b'{"code":-5022,"msg":"Post Only order will be rejected"}'))

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(BinanceAPIError) as cm:
                c.new_order(symbol="X", side="BUY", type="LIMIT", timeInForce="GTX", quantity="1", price="1")
        self.assertEqual(cm.exception.code, -5022)


if __name__ == "__main__":
    unittest.main()
