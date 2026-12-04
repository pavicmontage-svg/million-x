"""Glavna petlja bota: podaci -> režim -> signali -> ulazi -> obrana pozicija."""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, fields

from .binance_client import BinanceAPIError, BinanceFutures, NetworkError
from .brokers import ExitInfo, PaperBroker, PositionGone, StopWouldTrigger, SymbolFilters, parse_filters
from .config import Config
from .notifier import Notifier
from .state import Store
from .strategy import (BEAR, BULL, LONG, SHORT, Decision, Regime, baseline_from_daily,
                       compute_features, evaluate, initial_stop, next_stop, position_notional,
                       r_multiple, regime_from, warmup_bars)
from .util import d, fmt, hours_str, now_ms, round_step, utc_day, utc_str

LOCK_LABELS = {"gentle": "GENTLE (adaptivni buffer)", "tight": "TIGHT (bliži lock)",
               "halfway": "HALFWAY (50 % dobitka)", "custom": "CUSTOM"}


@dataclass
class Position:
    symbol: str
    side: str
    qty: str
    entry: float
    init_stop: float
    stop: float
    peak: float
    opened_ms: int
    entry_fee_usd: float = 0.0
    stop_tag: str = ""
    stop_id: int | None = None
    stop_updated_ms: int = 0
    canary: bool = False

    @property
    def qty_f(self) -> float:
        return float(self.qty)

    @property
    def dir(self) -> float:
        return 1.0 if self.side == LONG else -1.0

    @property
    def open_side(self) -> str:
        return "BUY" if self.side == LONG else "SELL"

    @property
    def close_side(self) -> str:
        return "SELL" if self.side == LONG else "BUY"


def _pos_from_dict(data: dict) -> Position:
    names = {f.name for f in fields(Position)}
    return Position(**{k: v for k, v in data.items() if k in names})


class Engine:
    def __init__(self, cfg: Config, mode: str, client: BinanceFutures, broker, store: Store,
                 notifier: Notifier, log: logging.Logger):
        self.cfg, self.mode, self.client, self.broker = cfg, mode, client, broker
        self.store, self.notifier, self.log = store, notifier, log
        self.symbols = list(cfg.bot.symbols)
        self.filters: dict[str, SymbolFilters] = {}
        self.funding_hours: dict[str, float] = {}
        self.positions: dict[str, Position] = {}
        self.manual_positions: dict[str, float] = {}
        self.cooldown_until: dict[str, int] = {}
        self.lock_mode = cfg.defense.lock_mode
        self.lock_pct = cfg.defense.lock_pct
        self.paused = False
        self.halted_day: str | None = None
        self.day_key = ""
        self.day_pnl = 0.0
        self.live_trades_done = 0
        self.live_armed = False
        self.regime = Regime()
        self.baseline: float | None = None
        self.bars: dict[str, dict | None] = {}
        self.decisions: dict[str, Decision] = {}
        self.marks: dict[str, dict] = {}
        self.events: deque = deque(maxlen=150)
        self.closed: deque = deque(maxlen=100)
        self.stats = {"trades": 0, "wins": 0, "gross_win": 0.0, "gross_loss": 0.0, "net": 0.0}
        self.commands: queue.Queue = queue.Queue()
        self.wake = threading.Event()
        self.snapshot: dict = {}
        self.last_bar_open = 0
        self.fresh_signal_pending = False
        self.last_time_sync = 0
        self.equity_cache: tuple[int, float | None] = (0, None)
        self.started_ms = now_ms()
        self.running = True
        self.errors_in_row = 0

    # ================================================================ util
    def _now(self) -> int:
        return now_ms() + self.client.time_offset_ms

    def event(self, msg: str, symbol: str | None = None, level: str = "info", notify: bool = False):
        self.events.appendleft({"t": self._now(), "msg": msg, "symbol": symbol, "level": level})
        text = f"{symbol}: {msg}" if symbol else msg
        {"warning": self.log.warning, "error": self.log.error, "debug": self.log.debug}.get(
            level, self.log.info)(text)
        if notify:
            self.notifier.send(f"{symbol} · {msg}" if symbol else msg)

    def _atr(self, sym: str) -> float | None:
        b = self.bars.get(sym)
        if not b:
            return None
        for v in reversed(b["f"].atr):
            if v:
                return v
        return None

    # ========================================================= persistence
    def save(self) -> None:
        data = {
            "version": 1, "mode": self.mode, "saved_utc": utc_str(self._now()),
            "positions": {s: asdict(p) for s, p in self.positions.items()},
            "cooldown_until": self.cooldown_until, "lock_mode": self.lock_mode,
            "lock_pct": self.lock_pct, "paused": self.paused, "halted_day": self.halted_day,
            "day_key": self.day_key, "day_pnl": self.day_pnl,
            "live_trades_done": self.live_trades_done, "regime_state": self.regime.state,
            "stats": self.stats,
        }
        if isinstance(self.broker, PaperBroker):
            data["paper_realized"] = self.broker.realized
        self.store.save(data)

    def load(self) -> None:
        data = self.store.load()
        for sym, p in (data.get("positions") or {}).items():
            self.positions[sym] = _pos_from_dict(p)
        self.cooldown_until = {k: int(v) for k, v in (data.get("cooldown_until") or {}).items()}
        self.lock_mode = data.get("lock_mode", self.lock_mode)
        self.lock_pct = float(data.get("lock_pct", self.lock_pct))
        self.paused = bool(data.get("paused", False))
        self.halted_day = data.get("halted_day")
        self.day_key = data.get("day_key", "")
        self.day_pnl = float(data.get("day_pnl", 0.0))
        self.live_trades_done = int(data.get("live_trades_done", 0))
        self.regime.state = data.get("regime_state", self.regime.state)
        self.stats.update(data.get("stats") or {})
        if isinstance(self.broker, PaperBroker):
            self.broker.realized = float(data.get("paper_realized", 0.0))
        for row in reversed(self.store.read_trades(100)):
            self.closed.append(row)

    # ============================================================= startup
    def startup(self) -> None:
        self.event(f"Pokrećem bota — mod {self.mode.upper()}, {len(self.symbols)} coinova, "
                   f"svijeće {self.cfg.bot.interval}", notify=True)
        self.client.sync_time()
        self.last_time_sync = now_ms()
        all_f = parse_filters(self.client.exchange_info())
        if "BTCUSDT" not in all_f:
            raise RuntimeError("BTCUSDT nije dostupan — režim se ne može računati")
        good = []
        for s in self.symbols:
            f = all_f.get(s)
            if not f:
                self.event("ne postoji na Binance USDⓈ-M futuresu — izbacujem iz liste", s, "warning")
                continue
            if f.status != "TRADING":
                self.event(f"status {f.status} — izbacujem iz liste", s, "warning")
                continue
            if f.min_notional > self.cfg.risk.max_notional_usd:
                self.event(f"burza traži min. {f.min_notional:g} USDT po nalogu, a max_notional_usd je "
                           f"{self.cfg.risk.max_notional_usd:g} — ovaj coin se neće trgovati", s, "warning")
            self.filters[s] = f
            good.append(s)
        self.symbols = good
        self.filters.setdefault("BTCUSDT", all_f["BTCUSDT"])
        try:
            for row in self.client.funding_info():
                self.funding_hours[row["symbol"]] = float(row.get("fundingIntervalHours") or 8)
        except (BinanceAPIError, NetworkError) as e:
            self.log.debug("fundingInfo: %s", e)
        self.load()
        if not self.day_key:
            self.day_key = utc_day(self._now())
        if self.mode in ("demo", "live"):
            self._prepare_account()
            self._reconcile()
        else:
            for p in self.positions.values():
                p.stop_id = self.broker.restore(p.symbol, p.side, p.qty_f, p.entry, p.stop)
        self._refresh_marks()
        self._refresh_baseline()
        self._update_regime()
        self._refresh_bars()
        self._build_radar()
        # signal sa svijeće zatvorene prije < 2 min još je svjež -> smije se ući odmah
        self.fresh_signal_pending = bool(self.last_bar_open) and \
            self._now() - (self.last_bar_open + self.cfg.interval_ms) < 120_000
        self.event(f"Režim: {self.regime.state} — BTC {self.regime.btc:,.2f} vs bazna linija "
                   f"{self.regime.baseline:,.2f} ({self.regime.pct:+.2f} %)")
        self.publish()
        self.save()

    def _prepare_account(self) -> None:
        if self.client.position_mode().get("dualSidePosition"):
            raise SystemExit("Račun je u Hedge modu. Bot radi samo u One-way modu "
                             "(Binance Futures → Preferences → Position Mode → One-way).")
        lev, mt = self.cfg.risk.leverage, self.cfg.risk.margin_type
        for s in self.symbols:
            try:
                self.client.set_leverage(s, lev)
            except BinanceAPIError as e:
                self.event(f"leverage {lev}x nije postavljen: {e.msg}", s, "warning")
            try:
                self.client.set_margin_type(s, mt)
            except BinanceAPIError as e:
                self.event(f"margin {mt} nije postavljen: {e.msg}", s, "warning")

    def _reconcile(self) -> None:
        amounts = self.broker.position_amounts()
        for sym, pos in list(self.positions.items()):
            amt = amounts.get(sym, 0.0)
            if abs(amt) == 0:
                self.event("pozicija je zatvorena dok bot nije radio", sym, "warning", notify=True)
                self._finalize(pos, "OFFLINE")
                continue
            if (amt > 0) != (pos.side == LONG):
                self.event("smjer pozicije na burzi ne odgovara spremljenom — bot je više ne dira",
                           sym, "error", notify=True)
                self.positions.pop(sym, None)
                continue
            f = self.filters.get(sym)
            if f and abs(abs(amt) - pos.qty_f) > float(f.step) / 2:
                pos.qty = fmt(round_step(abs(amt), f.step))
            stops = self.broker.bot_stops(sym)
            ids = {int(r["algoId"]) for r in stops}
            if pos.stop_id not in ids:
                pos.stop_id = None
                self.event("stop nije pronađen na burzi — postavljam novi", sym, "warning")
                self._protect(pos)
            for r in stops:
                if self.positions.get(sym) is pos and int(r["algoId"]) != pos.stop_id:
                    self.broker.cancel_stop(sym, int(r["algoId"]))
        for sym in self.symbols:
            if sym not in self.positions and sym not in amounts:
                for r in self.broker.bot_stops(sym):
                    self.broker.cancel_stop(sym, int(r["algoId"]))
        self.manual_positions = {s: a for s, a in amounts.items() if s not in self.positions}
        for s, a in self.manual_positions.items():
            self.event(f"ručna pozicija ({a:+g}) — bot je ne dira i ne trguje taj coin", s, "warning")

    # ================================================================ data
    def _refresh_marks(self) -> None:
        rows = self.client.premium_index()
        if isinstance(rows, dict):
            rows = [rows]
        wanted = set(self.symbols) | {"BTCUSDT"}
        marks = {}
        for r in rows:
            s = r.get("symbol")
            if s in wanted:
                rate = float(r.get("lastFundingRate") or 0.0)
                hours = self.funding_hours.get(s, 8.0) or 8.0
                marks[s] = {"mark": float(r["markPrice"]), "rate": rate,
                            "next": int(r.get("nextFundingTime") or 0),
                            "f8h": rate * 100.0 * 8.0 / hours}
        self.marks = marks
        self.broker.on_tick(marks)

    def _refresh_baseline(self) -> None:
        days = self.cfg.regime.baseline_days
        rows = self.client.klines("BTCUSDT", "1d", limit=days + 5)
        now = self._now()
        closes = [float(r[4]) for r in rows if int(r[6]) < now]
        self.baseline = baseline_from_daily(closes, days)

    def _update_regime(self) -> None:
        btc = self.marks.get("BTCUSDT", {}).get("mark", 0.0)
        new = regime_from(btc, self.baseline, self.regime.state, self.cfg.regime)
        if self.regime.btc and new.state != self.regime.state:
            self.event(f"Režim {self.regime.state} → {new.state} (BTC {new.pct:+.2f} % od bazne linije "
                       f"{new.baseline:,.0f})", notify=True)
        self.regime = new

    def _refresh_bars(self) -> None:
        s_cfg = self.cfg.signals
        need = warmup_bars(s_cfg)
        limit = min(1500, need + 150)
        now = self._now()
        latest = 0
        for sym in self.symbols:
            try:
                rows = self.client.klines(sym, self.cfg.bot.interval, limit=limit)
            except (BinanceAPIError, NetworkError) as e:
                self.event(f"svijeće nisu dohvaćene: {e}", sym, "warning")
                continue
            rows = [r for r in rows if int(r[6]) < now]          # samo zatvorene svijeće
            if len(rows) < need:
                self.bars[sym] = None
                continue
            t = [int(r[0]) for r in rows]
            h = [float(r[2]) for r in rows]
            lo = [float(r[3]) for r in rows]
            c = [float(r[4]) for r in rows]
            v = [float(r[5]) for r in rows]
            self.bars[sym] = {"t": t, "h": h, "l": lo, "c": c, "f": compute_features(h, lo, c, v, s_cfg)}
            latest = max(latest, t[-1])
        if latest:
            self.last_bar_open = latest
        else:  # ništa nije stiglo — probaj opet za minutu
            self.last_bar_open = max(self.last_bar_open, now - 2 * self.cfg.interval_ms + 60_000)
        for pos in self.positions.values():          # vrhovi iz svijeća nakon ulaza
            b = self.bars.get(pos.symbol)
            if not b:
                continue
            for i, t0 in enumerate(b["t"]):
                if t0 >= pos.opened_ms:
                    pos.peak = max(pos.peak, b["h"][i]) if pos.side == LONG else min(pos.peak, b["l"][i])

    def _bar_due(self) -> bool:
        if not self.last_bar_open:
            return True
        return self._now() >= self.last_bar_open + 2 * self.cfg.interval_ms + 3_000

    def _build_radar(self) -> None:
        sc, rc, fc = self.cfg.signals, self.cfg.regime, self.cfg.funding
        prev = self.decisions
        self.decisions = {}
        for sym in self.symbols:
            b = self.bars.get(sym)
            if not b:
                self.decisions[sym] = Decision(None, "nema dovoljno povijesti")
                continue
            f8h = self.marks.get(sym, {}).get("f8h")
            dec = evaluate(b["f"], b["c"], len(b["c"]) - 1, self.regime.state, f8h, sc, rc, fc)
            if self.filters[sym].min_notional > self.cfg.risk.max_notional_usd and dec.side:
                dec = Decision(None, "ispod minimuma burze", dec.metrics)
            self.decisions[sym] = dec
            interesting = dec.side is None and dec.status not in (
                "čeka proboj", "zagrijavanje", "nema dovoljno povijesti")
            if interesting and sym not in self.positions and prev.get(sym, Decision(None, "")).status != dec.status:
                self.event(f"proboj preskočen — {dec.status}", sym)

    # ============================================================ glavna petlja
    def step(self) -> None:
        self._process_commands()
        self._roll_day()
        if now_ms() - self.last_time_sync > 3_600_000:
            self.client.sync_time()
            self.last_time_sync = now_ms()
        self._refresh_marks()
        self._update_regime()
        self._check_closed()
        new_bar = False
        if self._bar_due():
            self._refresh_baseline()
            self._update_regime()
            self._refresh_bars()
            self._build_radar()
            new_bar = True
        self._manage_positions()
        if new_bar or self.fresh_signal_pending:
            self.fresh_signal_pending = False
            self._scan_and_enter()
        self.publish()
        self.save()

    def run_forever(self) -> None:
        self.startup()
        while self.running:
            t0 = time.time()
            try:
                self.step()
                self.errors_in_row = 0
            except SystemExit:
                raise
            except Exception as e:                       # bot ne smije pasti zbog jedne greške
                self.errors_in_row += 1
                if isinstance(e, BinanceAPIError) and e.code == -1021:
                    try:
                        self.client.sync_time()
                    except Exception:
                        pass
                if isinstance(e, (NetworkError, BinanceAPIError)):
                    self.log.warning("Greška u petlji (%s. zaredom): %s", self.errors_in_row, e)
                else:
                    self.log.exception("Neočekivana greška u petlji")
                if self.errors_in_row in (3, 20, 100):
                    self.notifier.send(f"⚠️ {self.errors_in_row} grešaka zaredom: {e}")
            wait = max(1.0, self.cfg.bot.poll_seconds - (time.time() - t0))
            if self.errors_in_row:
                wait = min(60.0, wait * (1 + min(self.errors_in_row, 4)))
            self.wake.wait(wait)
            self.wake.clear()
        self.save()

    def stop(self) -> None:
        self.running = False
        self.wake.set()

    def _roll_day(self) -> None:
        k = utc_day(self._now())
        if k != self.day_key:
            if self.day_key:
                self.event(f"Dnevni rezultat {self.day_key}: {self.day_pnl:+.2f} USDT", notify=True)
            self.day_key, self.day_pnl = k, 0.0
            if self.halted_day and self.halted_day != k:
                self.halted_day = None
                self.event("Novi dan — dnevni limit gubitka resetiran, ulazi ponovno dopušteni")

    def _process_commands(self) -> None:
        while True:
            try:
                cmd = self.commands.get_nowait()
            except queue.Empty:
                return
            kind = cmd.get("type")
            if kind == "lock":
                mode = cmd.get("mode", self.lock_mode)
                if mode not in LOCK_LABELS:
                    continue
                self.lock_mode = mode
                if mode == "custom":
                    self.lock_pct = float(min(90, max(25, float(cmd.get("pct", self.lock_pct)))))
                label = LOCK_LABELS[mode] + (f" {self.lock_pct:.0f} %" if mode == "custom" else "")
                self.event(f"Profit lock → {label} (stopovi se samo stežu, nikad ne olabave)", notify=True)
            elif kind == "pause":
                self.paused = bool(cmd.get("value"))
                self.event("Novi ulazi PAUZIRANI" if self.paused else "Novi ulazi ponovno UKLJUČENI", notify=True)
            elif kind == "flatten":
                self.event("Ručno zatvaranje svih pozicija s dashboarda", level="warning", notify=True)
                self.flatten_all("MANUAL")

    # ============================================================ pozicije
    def _check_closed(self) -> None:
        amounts = self.broker.position_amounts()
        for sym, pos in list(self.positions.items()):
            amt = amounts.get(sym, 0.0)
            if abs(amt) < 1e-12:
                self._finalize(pos, pos.stop_tag or "STOP")
                continue
            if (amt > 0) != (pos.side == LONG):
                self.event("smjer pozicije promijenjen izvana — bot je prestaje voditi", sym, "error", notify=True)
                self.positions.pop(sym, None)
                continue
            f = self.filters.get(sym)
            if f and abs(amt) < pos.qty_f - float(f.step) / 2:
                pos.qty = fmt(round_step(abs(amt), f.step))
                self.event(f"pozicija smanjena izvana na {pos.qty} — prilagođavam stop", sym, "warning")
                self._protect(pos)
        self.manual_positions = {s: a for s, a in amounts.items() if s not in self.positions}

    def _manage_positions(self) -> None:
        now = self._now()
        r, dc = self.cfg.risk, self.cfg.defense
        for sym, pos in list(self.positions.items()):
            m = self.marks.get(sym)
            if not m or self.positions.get(sym) is not pos:
                continue
            mark = m["mark"]
            pos.peak = max(pos.peak, mark) if pos.side == LONG else min(pos.peak, mark)
            if now - pos.opened_ms >= r.max_hold_hours * 3_600_000:
                self.event(f"vremenski limit {r.max_hold_hours:g} h — zatvaram", sym)
                self._close(pos, "TIME")
                continue
            if r.exit_on_regime_flip and ((pos.side == LONG and self.regime.state == BEAR) or
                                          (pos.side == SHORT and self.regime.state == BULL)):
                self.event(f"režim se okrenuo na {self.regime.state} — zatvaram {pos.side}", sym)
                self._close(pos, "REGIME")
                continue
            upd = next_stop(pos.side, pos.entry, pos.init_stop, pos.stop, pos.peak, self._atr(sym), dc,
                            self.lock_mode, self.lock_pct, self.cfg.execution.taker_fee_pct)
            if not upd.tag or (upd.stop - pos.stop) * pos.dir <= 0:
                continue
            move_pct = abs(upd.stop - pos.stop) / pos.stop * 100.0
            if move_pct < dc.min_stop_move_pct or now - pos.stop_updated_ms < dc.min_stop_update_seconds * 1000:
                continue
            if (mark - upd.stop) * pos.dir <= 0:          # cijena je već ispod nove razine
                self.event(f"{upd.tag}: cijena je već prešla zaštitnu razinu — zatvaram", sym)
                self._close(pos, upd.tag)
                continue
            old = pos.stop
            if self._protect(pos, stop=upd.stop):
                pos.stop_tag = upd.tag
                self.event(f"🛡 stop {old:.6g} → {pos.stop:.6g} ({upd.tag})", sym,
                           notify=self.cfg.telegram.notify_stop_moves)

    def _protect(self, pos: Position, stop: float | None = None, qty: str | None = None) -> bool:
        """Postavi (ili zamijeni) stop na burzi. Novi stop ide PRIJE otkazivanja starog."""
        f = self.filters[pos.symbol]
        new_stop = pos.stop if stop is None else stop
        qty_s = pos.qty if qty is None else qty
        trig = round_step(new_stop, f.tick, "down" if pos.side == LONG else "up")
        last_err: Exception | None = None
        sid = None
        for _ in range(2):
            try:
                sid = self.broker.place_stop(pos.symbol, pos.close_side, d(qty_s), trig)
                break
            except StopWouldTrigger:
                self.event("stop bi se odmah okinuo — zatvaram po tržišnoj cijeni", pos.symbol, "warning")
                self._close(pos, pos.stop_tag or "STOP")
                return False
            except PositionGone:
                return False                              # _check_closed će to obraditi
            except Exception as e:
                last_err = e
                time.sleep(1.0)
        if sid is None:
            if pos.stop_id is not None:
                self.event(f"novi stop nije postavljen ({last_err}) — stari stop ostaje aktivan",
                           pos.symbol, "error", notify=True)
                return False
            self.event(f"STOP NIJE POSTAVLJEN ({last_err}) — zatvaram poziciju radi sigurnosti",
                       pos.symbol, "error", notify=True)
            self._close(pos, "NOSTOP")
            return False
        old = pos.stop_id
        pos.stop_id, pos.stop, pos.qty = sid, float(trig), qty_s
        pos.stop_updated_ms = self._now()
        if old is not None and old != sid:
            self.broker.cancel_stop(pos.symbol, old)
        return True

    def _close(self, pos: Position, reason: str) -> bool:
        try:
            self.broker.close_market(pos.symbol, pos.close_side, d(pos.qty))
        except Exception as e:
            self.event(f"zatvaranje nije uspjelo ({e}) — stop ostaje na burzi", pos.symbol, "error", notify=True)
            return False
        self.broker.cancel_stop(pos.symbol, pos.stop_id)
        self._finalize(pos, reason)
        return True

    def _finalize(self, pos: Position, reason: str, info: ExitInfo | None = None) -> None:
        if self.positions.get(pos.symbol) is not pos:
            return
        try:
            info = info or self.broker.exit_info(pos)
        except Exception as e:
            self.log.warning("%s: exit_info nije dostupan (%s) — procjena po mark cijeni", pos.symbol, e)
            info = ExitInfo(price=self.marks.get(pos.symbol, {}).get("mark", pos.entry), qty=pos.qty_f)
        if self.mode != "paper":
            self.broker.cancel_stop(pos.symbol, pos.stop_id)   # ako je zatvorena ručno
        qty = info.qty or pos.qty_f
        if info.net_usd is not None:
            net = info.net_usd
        else:
            gross = (info.price - pos.entry) * qty * pos.dir
            net = gross - pos.entry_fee_usd - info.fees_usd + info.funding_usd
        notional = pos.entry * qty
        r_val = r_multiple(pos.side, pos.entry, pos.init_stop, info.price)
        now = self._now()
        row = {"closed_utc": utc_str(now), "symbol": pos.symbol, "side": pos.side,
               "entry": f"{pos.entry:.8g}", "exit": f"{info.price:.8g}", "qty": pos.qty,
               "notional_usd": f"{notional:.2f}", "hold": hours_str(now - pos.opened_ms),
               "net_pnl_usd": f"{net:.4f}", "ret_pct": f"{(net / notional * 100) if notional else 0:.2f}",
               "r": f"{r_val:.2f}", "reason": reason, "mode": self.mode}
        self.store.append_trade(row)
        self.closed.appendleft(row)
        self.stats["trades"] += 1
        self.stats["net"] += net
        if net > 0:
            self.stats["wins"] += 1
            self.stats["gross_win"] += net
        else:
            self.stats["gross_loss"] += -net
        self.day_pnl += net
        self.cooldown_until[pos.symbol] = now + self.cfg.signals.cooldown_bars * self.cfg.interval_ms
        self.positions.pop(pos.symbol, None)
        if self.mode == "live":
            self.live_trades_done += 1
        mark = "✅" if net >= 0 else "❌"
        self.event(f"{mark} ZATVORENO {pos.side} @ {info.price:.6g} · {reason} · {net:+.3f} USDT "
                   f"({r_val:+.2f}R)", pos.symbol, notify=True)
        if self.day_pnl <= -self.cfg.risk.max_daily_loss_usd and self.halted_day != self.day_key:
            self.halted_day = self.day_key
            self.event(f"Dnevni limit gubitka ({self.day_pnl:+.2f} USDT) — nema novih ulaza do sutra (UTC)",
                       level="warning", notify=True)

    def flatten_all(self, reason: str) -> None:
        for pos in list(self.positions.values()):
            self._close(pos, reason)

    # =============================================================== ulazi
    def _scan_and_enter(self) -> None:
        if self.paused:
            return
        if self.mode == "live" and not self.live_armed:
            return
        if self.halted_day == self.day_key:
            return
        now = self._now()
        cands = []
        for sym, dec in self.decisions.items():
            if not dec.side or sym in self.positions or sym in self.manual_positions:
                continue
            if self.cooldown_until.get(sym, 0) > now:
                continue
            cands.append((dec.score, sym, dec))
        cands.sort(key=lambda x: -x[0])
        for _, sym, dec in cands:
            if len(self.positions) >= self.cfg.risk.max_positions:
                self.event(f"signal {dec.side}, ali su svi slotovi puni", sym)
                continue
            try:
                self._enter(sym, dec)
            except (BinanceAPIError, NetworkError) as e:
                self.event(f"ulaz nije uspio: {e}", sym, "warning")

    def _enter(self, sym: str, dec: Decision) -> None:
        f, ex, risk = self.filters[sym], self.cfg.execution, self.cfg.risk
        side = dec.side
        is_long = side == LONG
        open_side = "BUY" if is_long else "SELL"
        atr_v, signal_px = dec.metrics["atr"], dec.metrics["close"]
        m = self.marks.get(sym, {})
        now = self._now()
        rate, nxt = m.get("rate", 0.0), m.get("next", 0)
        pays = (is_long and rate > 0) or (not is_long and rate < 0)
        if pays and nxt and 0 < nxt - now < self.cfg.funding.avoid_paying_within_min * 60_000:
            self.event(f"preskačem — naplata fundinga za {int((nxt - now) / 60000)} min", sym)
            return
        ref = m.get("mark") or signal_px
        _, dist_pct = initial_stop(side, ref, atr_v, risk)
        canary = self.mode == "live" and self.live_trades_done < self.cfg.live.canary_trades
        notional, why = position_notional(dist_pct, risk, f.min_notional,
                                          self.cfg.live.canary_notional_usd if canary else None)
        if notional <= 0:
            self.event(f"preskačem — {why}", sym)
            return
        qty = round_step(notional / ref, f.step, "down")
        if float(qty) < f.min_qty or float(qty) * ref < f.min_notional:
            qty = round_step(notional / ref, f.step, "up")
            if float(qty) * ref > notional * 1.10 or float(qty) < f.min_qty:
                self.event("preskačem — korak količine burze ne stane u limit nominala", sym)
                return
        chase = ex.max_chase_atr * atr_v
        cap = signal_px + chase if is_long else signal_px - chase
        f8 = dec.metrics.get("funding8h")
        self.event(f"SIGNAL {side} · mom {dec.metrics['mom']:+.2f}σ · stretch {dec.metrics['stretch']:+.2f} ATR"
                   f" · funding {f8 if f8 is not None else 0:+.4f}%/8h · stop {dist_pct:.2f} % · "
                   f"{float(qty) * ref:.2f} USDT{' · CANARY' if canary else ''}", sym)

        state = {"filled": 0.0, "cost": 0.0, "fee": 0.0, "t0": self._now()}   # t0 = prije prvog naloga

        def on_fill(q: float, avg: float, maker: bool) -> bool:
            if q <= 0:
                return True
            state["filled"] += q
            state["cost"] += q * avg
            state["fee"] += q * avg * ((ex.maker_fee_pct if maker else ex.taker_fee_pct) / 100.0)
            entry = state["cost"] / state["filled"]
            stop_px, _ = initial_stop(side, entry, atr_v, risk)
            qty_s = fmt(round_step(state["filled"], f.step, "nearest"))
            pos = self.positions.get(sym)
            if pos is None:
                pos = Position(symbol=sym, side=side, qty=qty_s, entry=entry, init_stop=stop_px, stop=stop_px,
                               peak=entry, opened_ms=state["t0"], entry_fee_usd=state["fee"], canary=canary)
                self.positions[sym] = pos
            else:
                pos.qty, pos.entry, pos.init_stop, pos.stop, pos.peak = qty_s, entry, stop_px, stop_px, entry
                pos.entry_fee_usd = state["fee"]
            return self._protect(pos)

        target = float(qty)
        if ex.entry_style != "taker":
            for _ in range(ex.maker_attempts):
                remaining = round_step(target - state["filled"], f.step, "down")
                if float(remaining) < max(f.min_qty, float(f.step)):
                    break
                bid, ask = self.broker.book(sym)
                px = bid if is_long else ask
                if (is_long and px > cap) or (not is_long and px < cap):
                    self.event("cijena je pobjegla od signala — ne jurim", sym)
                    break
                price = round_step(px, f.tick, "down" if is_long else "up")
                oid = self.broker.post_only(sym, open_side, remaining, price)
                if oid is None:
                    time.sleep(1.0)
                    continue
                deadline = time.time() + ex.maker_wait_seconds
                status, got, avg = "NEW", 0.0, 0.0
                while time.time() < deadline:
                    time.sleep(2.0)
                    status, got, avg = self.broker.order_fill(sym, oid)
                    if status in ("FILLED", "CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"):
                        break
                if status != "FILLED":
                    got, avg = self.broker.cancel(sym, oid)
                if got > 0 and not on_fill(got, avg, True):
                    return                                  # zaštita nije uspjela -> pozicija zatvorena
                if state["filled"] >= target * 0.999:
                    break
        if ex.entry_style in ("maker_then_taker", "taker"):
            remaining = round_step(target - state["filled"], f.step, "down")
            if float(remaining) >= max(f.min_qty, float(f.step)):
                bid, ask = self.broker.book(sym)
                px = ask if is_long else bid
                if (is_long and px <= cap) or (not is_long and px >= cap):
                    cap_px = round_step(cap, f.tick, "down" if is_long else "up")
                    try:
                        got, avg = self.broker.ioc(sym, open_side, remaining, cap_px)
                    except BinanceAPIError as e:
                        self.event(f"taker ostatak odbijen: {e.msg}", sym, "warning")
                        got, avg = 0.0, 0.0
                    if got > 0 and not on_fill(got, avg, False):
                        return
                elif state["filled"] == 0:
                    self.event("cijena je pobjegla od signala — preskačem ulaz", sym)
        pos = self.positions.get(sym)
        if not pos:
            if state["filled"] == 0:
                self.event("nalog nije ispunjen — nema ulaza", sym)
            return
        self.event(f"🟢 OTVORENO {side} {pos.qty} @ {pos.entry:.6g} · stop {pos.stop:.6g} "
                   f"({abs(pos.entry - pos.stop) / pos.entry * 100:.2f} %) · "
                   f"{pos.qty_f * pos.entry:.2f} USDT", sym, notify=True)

    # =========================================================== snapshot
    def _equity(self) -> float | None:
        if isinstance(self.broker, PaperBroker):
            return self.broker.equity()
        ts, val = self.equity_cache
        if now_ms() - ts > 60_000:
            try:
                val = self.broker.equity()
            except Exception as e:
                self.log.debug("equity: %s", e)
            self.equity_cache = (now_ms(), val)
        return val

    def publish(self) -> None:
        now = self._now()
        pos_rows = []
        for p in self.positions.values():
            mark = self.marks.get(p.symbol, {}).get("mark", p.entry)
            pnl = (mark - p.entry) * p.qty_f * p.dir - p.entry_fee_usd
            pos_rows.append({
                "symbol": p.symbol, "side": p.side, "entry": p.entry, "mark": mark, "stop": p.stop,
                "stop_tag": p.stop_tag or "INIT", "dist_pct": abs(mark - p.stop) / mark * 100 if mark else 0,
                "notional": mark * p.qty_f, "pnl": pnl, "r": r_multiple(p.side, p.entry, p.init_stop, mark),
                "hold": hours_str(now - p.opened_ms), "armed": p.stop_id is not None, "canary": p.canary})
        radar = []
        for sym in self.symbols:
            dec = self.decisions.get(sym) or Decision(None, "—")
            m = self.marks.get(sym, {})
            status = dec.status
            if sym in self.positions:
                status = f"U POZICIJI ({self.positions[sym].side})"
            elif sym in self.manual_positions:
                status = "ručna pozicija"
            elif self.cooldown_until.get(sym, 0) > now:
                status = f"cooldown {hours_str(self.cooldown_until[sym] - now)}"
            radar.append({"symbol": sym, "mark": m.get("mark"), "mom": dec.metrics.get("mom"),
                          "stretch": dec.metrics.get("stretch"), "funding8h": m.get("f8h"),
                          "status": status, "signal": dec.side})
        best = None
        sigs = [(dec.score, s, dec) for s, dec in self.decisions.items() if dec.side]
        if sigs:
            _, s, dec = max(sigs, key=lambda x: x[0])
            best = {"symbol": s, "side": dec.side, "mom": dec.metrics.get("mom"),
                    "stretch": dec.metrics.get("stretch")}
        st = self.stats
        pf = (st["gross_win"] / st["gross_loss"]) if st["gross_loss"] > 0 else None
        self.snapshot = {
            "mode": self.mode, "armed": self.live_armed if self.mode == "live" else None,
            "now": now, "started": self.started_ms, "interval": self.cfg.bot.interval,
            "regime": self.regime.as_dict(), "equity": self._equity(), "day_pnl": self.day_pnl,
            "regime_cfg": {"arm": self.cfg.regime.bear_arm_pct, "disarm": self.cfg.regime.bear_disarm_pct,
                           "bull": self.cfg.regime.bull_min_pct,
                           "neutral_trades": self.cfg.regime.trade_in_neutral},
            "max_daily_loss": self.cfg.risk.max_daily_loss_usd,
            "paused": self.paused, "halted": self.halted_day == self.day_key,
            "lock": {"mode": self.lock_mode, "pct": self.lock_pct},
            "slots": {"used": len(self.positions), "max": self.cfg.risk.max_positions},
            "max_notional": self.cfg.risk.max_notional_usd,
            "radar": radar, "best": best, "positions": pos_rows, "closed": list(self.closed)[:50],
            "events": list(self.events)[:80],
            "stats": {"trades": st["trades"], "wins": st["wins"], "net": st["net"], "pf": pf,
                      "wr": (st["wins"] / st["trades"] * 100) if st["trades"] else None},
            "next_bar": self.last_bar_open + 2 * self.cfg.interval_ms if self.last_bar_open else None,
        }
