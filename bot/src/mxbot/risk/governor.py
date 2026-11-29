"""Account-level protection state machine (spec 6, "Zaštitni mehanizmi").

Pure logic: feed it equity marks, closed trades, fees and cash flows; ask it whether
a strategy may open a position and with which risk multiplier. The backtest and the
live bot use the same class; live persists `to_dict()` in SQLite.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

DAY_MS = 86_400_000


@dataclass
class GovernorConfig:
    daily_loss_limit_pct: float = 2.0
    loss_streak_trades: int = 3
    loss_streak_pause_hours: float = 24.0
    drawdown_half_risk_pct: float = 10.0
    drawdown_half_risk_recover_pct: float = 5.0
    drawdown_kill_pct: float = 15.0
    restart_half_risk_until_gain_pct: float = 5.0
    max_daily_fee_pct: float = 0.3
    max_entries_per_symbol_day: dict[str, int] = field(default_factory=lambda: {"A": 2, "C1": 4, "C2": 4})

    @classmethod
    def from_settings(cls, s) -> "GovernorConfig":
        r = s.risk
        return cls(daily_loss_limit_pct=r.daily_loss_limit_pct, loss_streak_trades=r.loss_streak_trades,
                   loss_streak_pause_hours=r.loss_streak_pause_hours,
                   drawdown_half_risk_pct=r.drawdown_half_risk_pct,
                   drawdown_half_risk_recover_pct=r.drawdown_half_risk_recover_pct,
                   drawdown_kill_pct=r.drawdown_kill_pct,
                   restart_half_risk_until_gain_pct=r.restart_half_risk_until_gain_pct,
                   max_daily_fee_pct=r.brakes.max_daily_fee_pct,
                   max_entries_per_symbol_day={"A": r.brakes.max_entries_per_symbol_day_a,
                                               "C1": r.brakes.max_entries_per_symbol_day_c,
                                               "C2": r.brakes.max_entries_per_symbol_day_c})


@dataclass
class Event:
    ts_ms: int
    kind: str          # daily_limit, half_risk_on, half_risk_off, kill, loss_streak_pause, fee_brake, ...
    detail: str = ""


class RiskGovernor:
    def __init__(self, cfg: GovernorConfig, equity: float, ts_ms: int):
        self.cfg = cfg
        self.peak = equity
        self.day = ts_ms // DAY_MS
        self.day_start_equity = equity
        self.daily_blocked = False
        self.half_risk = False
        self.killed = False
        self.restart_half_until: Optional[float] = None
        self.loss_streak: dict[str, int] = {}
        self.paused_until: dict[str, int] = {}
        self.fees_today = 0.0
        self.fee_blocked = False
        self.entries_today: dict[tuple[str, str], int] = {}
        self.events: list[Event] = []
        self.last_equity = equity

    # ---- inputs --------------------------------------------------------------------
    def _new_day(self, ts_ms: int, equity: float) -> None:
        d = ts_ms // DAY_MS
        if d != self.day:
            self.day = d
            self.day_start_equity = equity
            self.daily_blocked = False
            self.fees_today = 0.0
            self.fee_blocked = False
            self.entries_today.clear()

    def on_equity(self, ts_ms: int, equity: float) -> list[Event]:
        """Mark-to-market equity (realised + unrealised, after cash-flow correction)."""
        out: list[Event] = []
        self._new_day(ts_ms, equity)
        self.last_equity = equity
        if self.killed:
            return out
        self.peak = max(self.peak, equity)
        dd = 1 - equity / self.peak if self.peak > 0 else 0.0
        if not self.daily_blocked and equity <= self.day_start_equity * (1 - self.cfg.daily_loss_limit_pct / 100):
            self.daily_blocked = True
            out.append(Event(ts_ms, "daily_limit", f"equity {equity:.2f} vs day start {self.day_start_equity:.2f}"))
        if dd * 100 >= self.cfg.drawdown_kill_pct:
            self.killed = True
            out.append(Event(ts_ms, "kill", f"drawdown {dd * 100:.2f}% from peak {self.peak:.2f}"))
        elif not self.half_risk and dd * 100 >= self.cfg.drawdown_half_risk_pct:
            self.half_risk = True
            out.append(Event(ts_ms, "half_risk_on", f"drawdown {dd * 100:.2f}%"))
        elif self.half_risk and dd * 100 < self.cfg.drawdown_half_risk_recover_pct:
            self.half_risk = False
            out.append(Event(ts_ms, "half_risk_off", f"drawdown {dd * 100:.2f}%"))
        if self.restart_half_until is not None and equity >= self.restart_half_until:
            self.restart_half_until = None
            out.append(Event(ts_ms, "restart_half_risk_off", f"equity {equity:.2f}"))
        self.events.extend(out)
        return out

    def on_trade_closed(self, strategy: str, pnl: float, ts_ms: int) -> list[Event]:
        out: list[Event] = []
        if pnl < 0:
            n = self.loss_streak.get(strategy, 0) + 1
            self.loss_streak[strategy] = n
            if n >= self.cfg.loss_streak_trades:
                self.paused_until[strategy] = ts_ms + int(self.cfg.loss_streak_pause_hours * 3_600_000)
                self.loss_streak[strategy] = 0
                out.append(Event(ts_ms, "loss_streak_pause", f"{strategy}: {n} losses in a row"))
        else:
            self.loss_streak[strategy] = 0
        self.events.extend(out)
        return out

    def on_fee(self, fee: float, ts_ms: int, capital: float) -> list[Event]:
        self._new_day(ts_ms, self.last_equity)
        self.fees_today += fee
        if not self.fee_blocked and self.fees_today > capital * self.cfg.max_daily_fee_pct / 100:
            self.fee_blocked = True
            ev = [Event(ts_ms, "fee_brake", f"fees today {self.fees_today:.2f}")]
            self.events.extend(ev)
            return ev
        return []

    def on_entry(self, strategy: str, symbol: str) -> None:
        k = (strategy, symbol)
        self.entries_today[k] = self.entries_today.get(k, 0) + 1

    def cashflow(self, amount: float) -> None:
        """External deposit (+) / withdrawal (-): never profit or loss."""
        self.peak += amount
        self.day_start_equity += amount
        self.last_equity += amount
        if self.restart_half_until is not None:
            self.restart_half_until += amount

    def reset_peak(self, equity: float, ts_ms: int) -> None:
        """Owner command `restart --reset-peak`: new peak, kill cleared, half risk until +5 %."""
        self.peak = equity
        self.killed = False
        self.half_risk = False
        self.restart_half_until = equity * (1 + self.cfg.restart_half_risk_until_gain_pct / 100)
        self.events.append(Event(ts_ms, "restart_reset_peak", f"equity {equity:.2f}"))

    def owner_full_risk(self) -> None:
        """Owner command: back to full risk before the +5 % target."""
        self.restart_half_until = None

    # ---- outputs ---------------------------------------------------------------------
    def risk_multiplier(self) -> float:
        return 0.5 if (self.half_risk or self.restart_half_until is not None) else 1.0

    def entry_block_reason(self, strategy: str, symbol: str, ts_ms: int) -> Optional[str]:
        if self.killed:
            return "kill_switch"
        if self.daily_blocked:
            return "daily_limit"
        if self.fee_blocked:
            return "fee_brake"
        if self.paused_until.get(strategy, 0) > ts_ms:
            return "loss_streak_pause"
        cap = self.cfg.max_entries_per_symbol_day.get(strategy)
        if cap is not None and self.entries_today.get((strategy, symbol), 0) >= cap:
            return "max_entries_per_day"
        return None

    def drawdown_pct(self) -> float:
        return (1 - self.last_equity / self.peak) * 100 if self.peak > 0 else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k not in ("cfg", "events")} | {
            "entries_today": {f"{a}|{b}": n for (a, b), n in self.entries_today.items()}}
