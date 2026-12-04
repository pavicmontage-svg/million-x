import calendar
import json
import logging
import math
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_exchange import FakeClock, FakeExchange  # noqa: E402

from regime_bot.brokers import BinanceBroker, PaperBroker  # noqa: E402
from regime_bot.config import Config  # noqa: E402
from regime_bot.dashboard import Dashboard  # noqa: E402
from regime_bot.engine import Engine, Position  # noqa: E402
from regime_bot.notifier import Notifier  # noqa: E402
from regime_bot.state import Store  # noqa: E402
from regime_bot.strategy import BEAR, BULL, LONG, SHORT  # noqa: E402

START = calendar.timegm((2026, 12, 4, 17, 0, 30, 0, 0, 0))   # 30 s nakon pune ure (UTC)
LOG = logging.getLogger("test")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


def sol_breakout(up=True):
    phase = 46 if up else 22              # 24 svijeće prije proboja cijena je bila na suprotnom kraju
    c = [100 + math.sin(2 * math.pi * (i + phase) / 48) for i in range(398)]
    c.append(101.6 if up else 98.4)
    return c


def flat(level, amp, n=399):
    return [level + amp * math.sin(2 * math.pi * i / 48) for i in range(n)]


class EngineTestBase(unittest.TestCase):
    def make(self, mode="demo", bear=False, state_dir=None, fx=None, clock=None):
        self.clock = clock or FakeClock(START)
        for target in ("regime_bot.util.time", "regime_bot.engine.time", "regime_bot.brokers.time"):
            p = mock.patch(target, self.clock)
            p.start()
            self.addCleanup(p.stop)
        if fx is None:
            fx = FakeExchange(self.clock)
            if bear:
                fx.add_symbol("BTCUSDT", flat(63115, 50), tick="0.10", step="0.001", min_notional=100,
                              daily=[70248.31] * 40)
                fx.add_symbol("SOLUSDT", sol_breakout(up=False))
            else:
                fx.add_symbol("BTCUSDT", flat(105000, 50), tick="0.10", step="0.001", min_notional=100,
                              daily=[100000.0] * 40)
                fx.add_symbol("SOLUSDT", sol_breakout(up=True))
            fx.add_symbol("ETHUSDT", flat(3000, 10), step="0.001", min_notional=20)
        self.fx = fx
        if state_dir is None:
            self.tmp = tempfile.TemporaryDirectory()
            self.addCleanup(self.tmp.cleanup)
            state_dir = Path(self.tmp.name)
        self.state_dir = state_dir
        cfg = Config()
        cfg.bot.symbols = ["BTCUSDT", "SOLUSDT", "ETHUSDT"]
        cfg.bot.mode = mode
        self.cfg = cfg
        broker = PaperBroker(fx, cfg, LOG) if mode == "paper" else BinanceBroker(fx, cfg, LOG)
        eng = Engine(cfg, mode, fx, broker, Store(state_dir), Notifier(False, LOG), LOG)
        return eng


class TestDemoFlow(EngineTestBase):
    def test_long_entry_lock_ratchet_and_exchange_stop_exit(self):
        eng = self.make("demo")
        fx = self.fx
        fx.first_fill_fraction = 0.5                       # prvi post-only nalog se puni samo do pola
        eng.startup()
        self.assertEqual(eng.regime.state, BULL)
        self.assertIn(("leverage", "SOLUSDT", 3), fx.calls)
        self.assertEqual(eng.decisions["SOLUSDT"].side, LONG, eng.decisions["SOLUSDT"].status)
        self.assertIsNone(eng.decisions["ETHUSDT"].side)
        eng.step()
        pos = eng.positions.get("SOLUSDT")
        self.assertIsNotNone(pos, [e["msg"] for e in eng.events])
        self.assertEqual(pos.side, LONG)
        self.assertAlmostEqual(fx.positions["SOLUSDT"]["amt"], pos.qty_f)
        self.assertLessEqual(pos.qty_f * pos.entry, 15.0 * 1.10)
        self.assertGreaterEqual(pos.qty_f * pos.entry, 5.0)
        # svi ulazi bili su post-only (maker), nijedan taker
        entries = [c[1] for c in fx.calls if c[0] == "new_order"]
        self.assertTrue(all(p["timeInForce"] == "GTX" for p in entries), entries)
        self.assertEqual(len(entries), 2)
        # djelomično punjenje -> stop za pola, pa zamjena stopom za cijelu poziciju
        algos_created = [c[1] for c in fx.calls if c[0] == "new_algo"]
        self.assertEqual(len(algos_created), 2)
        live = fx.open_algos("SOLUSDT")
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["side"], "SELL")
        self.assertEqual(live[0]["quantity"], pos.qty)
        self.assertAlmostEqual(float(live[0]["triggerPrice"]), pos.stop)
        self.assertLess(pos.stop, pos.entry)
        self.assertGreaterEqual((pos.entry - pos.stop) / pos.entry * 100, 0.8 - 1e-6)

        # +1.2R -> lock 65 %
        R = pos.entry - pos.init_stop
        self.clock.sleep(60)
        new_px = round(pos.entry + 1.2 * R, 2)
        fx.set_price("SOLUSDT", new_px)
        eng.step()
        self.assertEqual(pos.stop_tag, "LOCK65")
        self.assertAlmostEqual(pos.stop, pos.entry + 0.65 * (new_px - pos.entry), delta=0.011)
        self.assertEqual(len(fx.open_algos("SOLUSDT")), 1)
        self.assertAlmostEqual(float(fx.open_algos("SOLUSDT")[0]["triggerPrice"]), pos.stop)

        # labaviji mod NE smije olabaviti stop
        before = pos.stop
        eng.commands.put({"type": "lock", "mode": "halfway"})
        self.clock.sleep(40)
        eng.step()
        self.assertEqual(pos.stop, before)
        eng.commands.put({"type": "lock", "mode": "custom", "pct": 90})
        self.clock.sleep(40)
        eng.step()
        self.assertEqual(pos.stop_tag, "LOCK90")
        self.assertGreater(pos.stop, before)
        self.assertEqual(len(fx.open_algos("SOLUSDT")), 1)

        # cijena padne kroz stop -> burza zatvori, bot to prepozna i obračuna
        fx.set_price("SOLUSDT", round(pos.stop - 0.05, 2))
        self.assertEqual(fx.positions["SOLUSDT"]["amt"], 0)
        self.clock.sleep(15)
        eng.step()
        self.assertNotIn("SOLUSDT", eng.positions)
        row = eng.closed[0]
        self.assertEqual(row["reason"], "LOCK90")
        realized = sum(float(t["realizedPnl"]) for t in fx.trades)
        fees = sum(float(t["commission"]) for t in fx.trades)
        self.assertAlmostEqual(float(row["net_pnl_usd"]), realized - fees, places=3)
        self.assertGreater(float(row["net_pnl_usd"]), 0)
        self.assertEqual(fx.open_algos("SOLUSDT"), [])
        self.assertGreater(eng.cooldown_until["SOLUSDT"], eng._now())
        self.assertTrue((self.state_dir / "trades.csv").exists())
        json.dumps(eng.snapshot, default=str)               # dashboard mora moći serijalizirati stanje

    def test_bear_regime_short_and_stop_loss(self):
        eng = self.make("demo", bear=True)
        fx = self.fx
        eng.startup()
        self.assertEqual(eng.regime.state, BEAR)
        self.assertEqual(eng.decisions["SOLUSDT"].side, SHORT, eng.decisions["SOLUSDT"].status)
        eng.step()
        pos = eng.positions["SOLUSDT"]
        self.assertEqual(pos.side, SHORT)
        self.assertLess(fx.positions["SOLUSDT"]["amt"], 0)
        a = fx.open_algos("SOLUSDT")[0]
        self.assertEqual(a["side"], "BUY")
        self.assertGreater(float(a["triggerPrice"]), pos.entry)
        fx.set_price("SOLUSDT", round(pos.stop + 0.05, 2))  # skok preko stopa
        self.clock.sleep(15)
        eng.step()
        row = eng.closed[0]
        self.assertEqual(row["reason"], "STOP")
        self.assertLess(float(row["net_pnl_usd"]), 0)
        self.assertAlmostEqual(float(row["r"]), -1.0, delta=0.15)
        self.assertLess(eng.day_pnl, 0)

    def test_stop_that_would_trigger_closes_at_market(self):
        eng = self.make("demo")
        fx = self.fx
        eng.startup()
        px = fx.price["ETHUSDT"]
        fx._fill("ETHUSDT", "BUY", 0.005, px, False)
        pos = Position(symbol="ETHUSDT", side=LONG, qty="0.005", entry=px, init_stop=px * 0.99,
                       stop=round(px + 5, 2), peak=px, opened_ms=eng._now() - 1000)
        eng.positions["ETHUSDT"] = pos
        self.assertFalse(eng._protect(pos))
        self.assertNotIn("ETHUSDT", eng.positions)
        self.assertEqual(fx.positions["ETHUSDT"]["amt"], 0)
        self.assertEqual(fx.open_algos("ETHUSDT"), [])

    def test_restart_restores_missing_stop_and_detects_offline_close(self):
        eng = self.make("demo")
        fx = self.fx
        eng.startup()
        eng.step()
        old_id = eng.positions["SOLUSDT"].stop_id
        eng.save()
        fx.cancel_algo_order(old_id)                        # netko je obrisao stop dok bot nije radio
        eng2 = self.make("demo", state_dir=self.state_dir, fx=fx, clock=self.clock)
        eng2.startup()
        pos2 = eng2.positions["SOLUSDT"]
        live = fx.open_algos("SOLUSDT")
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["algoId"], pos2.stop_id)
        self.assertNotEqual(pos2.stop_id, old_id)
        eng2.save()
        # pozicija se zatvori dok bot ne radi
        fx.set_price("SOLUSDT", round(pos2.stop - 0.05, 2))
        eng3 = self.make("demo", state_dir=self.state_dir, fx=fx, clock=self.clock)
        eng3.startup()
        self.assertNotIn("SOLUSDT", eng3.positions)
        self.assertEqual(eng3.closed[0]["reason"], "OFFLINE")

    def test_manual_position_is_left_alone(self):
        eng = self.make("demo")
        fx = self.fx
        fx._fill("SOLUSDT", "SELL", 1.0, 100.0, False)     # korisnikova ručna pozicija
        eng.startup()
        eng.step()
        self.assertNotIn("SOLUSDT", eng.positions)
        self.assertAlmostEqual(fx.positions["SOLUSDT"]["amt"], -1.0)
        self.assertEqual(fx.open_algos("SOLUSDT"), [])


class TestPaperFlow(EngineTestBase):
    def test_paper_taker_fallback_and_pnl_accounting(self):
        eng = self.make("paper")
        fx = self.fx
        eng.startup()
        eng.step()
        pos = eng.positions["SOLUSDT"]
        bid, ask = fx.book("SOLUSDT")
        self.assertAlmostEqual(pos.entry, ask)              # post-only se nije punio -> taker do granice
        R = pos.entry - pos.init_stop
        self.clock.sleep(60)
        fx.set_price("SOLUSDT", round(pos.entry + 1.5 * R, 2))
        eng.step()
        self.assertEqual(pos.stop_tag, "LOCK65")
        trig = pos.stop
        self.clock.sleep(60)
        mark = round(trig - 0.10, 2)
        fx.set_price("SOLUSDT", mark)
        eng.step()
        self.assertNotIn("SOLUSDT", eng.positions)
        row = eng.closed[0]
        qty = float(row["qty"])
        exit_px = min(mark, trig) * (1 - 0.0005)
        expected = (exit_px - pos.entry) * qty - pos.entry * qty * 0.0005 - exit_px * qty * 0.0005
        self.assertAlmostEqual(float(row["net_pnl_usd"]), expected, places=4)
        self.assertAlmostEqual(eng.broker.equity(), 1000 + expected, places=4)
        self.assertEqual(row["reason"], "LOCK65")

    def test_pause_blocks_entries(self):
        eng = self.make("paper")
        eng.startup()
        eng.commands.put({"type": "pause", "value": True})
        eng.step()
        self.assertEqual(eng.positions, {})
        self.assertTrue(eng.paused)


class TestDashboard(EngineTestBase):
    def test_token_required_and_commands(self):
        eng = self.make("paper")
        eng.startup()
        dash = Dashboard(eng, "127.0.0.1", 0, self.state_dir, LOG)
        dash.start()
        self.addCleanup(dash.stop)
        port = dash.server.server_address[1]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f"http://127.0.0.1:{port}"

        def call(path, headers=None, data=None):
            req = urllib.request.Request(base + path, headers=headers or {}, data=data)
            try:
                with opener.open(req, timeout=5) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()

        self.assertEqual(call("/")[0], 403)
        code, body = call(f"/?t={dash.token}")
        self.assertEqual(code, 200)
        self.assertIn(b"Regime Bot", body)
        code, body = call("/api/state", {"X-Bot-Token": dash.token})
        self.assertEqual(code, 200)
        snap = json.loads(body)
        self.assertIn("regime", snap)
        self.assertEqual(len(snap["radar"]), 3)
        cmd = json.dumps({"type": "pause", "value": True}).encode()
        self.assertEqual(call(f"/api/command?t={dash.token}", {"Content-Type": "application/json"}, cmd)[0], 403)
        self.assertEqual(call("/api/command", {"X-Bot-Token": "krivi"}, cmd)[0], 403)
        self.assertEqual(call("/api/command", {"X-Bot-Token": dash.token, "Content-Type": "application/json"},
                              cmd)[0], 200)
        eng._process_commands()
        self.assertTrue(eng.paused)


if __name__ == "__main__":
    unittest.main()
