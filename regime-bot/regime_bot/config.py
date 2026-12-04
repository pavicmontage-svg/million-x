"""Učitavanje i provjera postavki iz config.toml."""
from __future__ import annotations

import dataclasses
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .util import INTERVAL_MINUTES

if sys.version_info < (3, 11):  # tomllib je u standardnoj biblioteci od 3.11
    raise SystemExit("Potreban je Python 3.11 ili noviji.")
import tomllib

DEFAULT_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "HYPEUSDT", "SUIUSDT",
    "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "ARBUSDT", "WLDUSDT",
]


@dataclass
class BotCfg:
    mode: str = "paper"
    symbols: list = field(default_factory=lambda: list(DEFAULT_SYMBOLS))
    interval: str = "1h"
    poll_seconds: int = 15
    state_dir: str = "state"
    paper_equity_usd: float = 1000.0


@dataclass
class RegimeCfg:
    baseline_days: int = 30
    bear_arm_pct: float = 7.0
    bear_disarm_pct: float = 3.0
    bull_min_pct: float = 0.0
    trade_in_neutral: bool = False
    longs_in_bear: bool = False


@dataclass
class SignalCfg:
    breakout_bars: int = 48
    momentum_bars: int = 24
    min_momentum: float = 0.8
    ema_bars: int = 50
    max_stretch_atr: float = 5.0
    atr_bars: int = 14
    min_volume_ratio: float = 1.0
    volume_bars: int = 20
    cooldown_bars: int = 6


@dataclass
class FundingCfg:
    max_long_funding_8h_pct: float = 0.03
    max_short_funding_8h_pct: float = 0.03
    avoid_paying_within_min: int = 10


@dataclass
class RiskCfg:
    max_positions: int = 4
    max_notional_usd: float = 15.0
    risk_per_trade_usd: float = 0.5
    leverage: int = 3
    margin_type: str = "ISOLATED"
    stop_atr_mult: float = 2.0
    min_stop_pct: float = 0.8
    max_stop_pct: float = 6.0
    max_hold_hours: float = 72.0
    max_daily_loss_usd: float = 3.0
    exit_on_regime_flip: bool = True


@dataclass
class DefenseCfg:
    breakeven_at_r: float = 1.0
    trail_activate_r: float = 1.5
    trail_atr_mult: float = 3.0
    tight_trail_atr_mult: float = 1.5
    lock_mode: str = "custom"
    lock_pct: float = 65.0
    lock_activate_r: float = 1.0
    min_stop_move_pct: float = 0.10
    min_stop_update_seconds: int = 30


@dataclass
class ExecCfg:
    entry_style: str = "maker_then_taker"
    maker_wait_seconds: int = 20
    maker_attempts: int = 3
    max_chase_atr: float = 0.3
    maker_fee_pct: float = 0.02
    taker_fee_pct: float = 0.05
    working_type: str = "MARK_PRICE"
    paper_stop_slippage_pct: float = 0.05


@dataclass
class LiveCfg:
    canary_trades: int = 5
    canary_notional_usd: float = 6.0


@dataclass
class DashCfg:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8787


@dataclass
class TelegramCfg:
    enabled: bool = False
    notify_stop_moves: bool = False


@dataclass
class BacktestCfg:
    months: int = 12
    initial_equity_usd: float = 1000.0
    phases: int = 3
    slippage_pct: float = 0.05
    min_notional_usd: float = 5.0


@dataclass
class Config:
    bot: BotCfg = field(default_factory=BotCfg)
    regime: RegimeCfg = field(default_factory=RegimeCfg)
    signals: SignalCfg = field(default_factory=SignalCfg)
    funding: FundingCfg = field(default_factory=FundingCfg)
    risk: RiskCfg = field(default_factory=RiskCfg)
    defense: DefenseCfg = field(default_factory=DefenseCfg)
    execution: ExecCfg = field(default_factory=ExecCfg)
    live: LiveCfg = field(default_factory=LiveCfg)
    dashboard: DashCfg = field(default_factory=DashCfg)
    telegram: TelegramCfg = field(default_factory=TelegramCfg)
    backtest: BacktestCfg = field(default_factory=BacktestCfg)

    @property
    def interval_ms(self) -> int:
        return INTERVAL_MINUTES[self.bot.interval] * 60_000

    @property
    def state_path(self) -> Path:
        return Path(self.bot.state_dir)


class ConfigError(Exception):
    pass


def _fill(section_obj, data: dict, name: str, warnings: list):
    known = {f.name: f for f in dataclasses.fields(section_obj)}
    for key, value in data.items():
        if key not in known:
            warnings.append(f"[{name}] nepoznata postavka '{key}' — zanemarujem")
            continue
        default = getattr(section_obj, key)
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"[{name}] {key} mora biti true/false")
        elif isinstance(default, int) and not isinstance(default, bool):
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ConfigError(f"[{name}] {key} mora biti cijeli broj")
        elif isinstance(default, float):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigError(f"[{name}] {key} mora biti broj")
            value = float(value)
        elif isinstance(default, str):
            if not isinstance(value, str):
                raise ConfigError(f"[{name}] {key} mora biti tekst")
        elif isinstance(default, list):
            if not isinstance(value, list):
                raise ConfigError(f"[{name}] {key} mora biti lista")
        setattr(section_obj, key, value)


def validate(cfg: Config) -> None:
    b, r, dfn, e = cfg.bot, cfg.risk, cfg.defense, cfg.execution
    if b.mode not in ("paper", "demo", "live"):
        raise ConfigError("bot.mode mora biti 'paper', 'demo' ili 'live'")
    if b.interval not in INTERVAL_MINUTES:
        raise ConfigError(f"bot.interval mora biti jedan od: {', '.join(INTERVAL_MINUTES)}")
    if not b.symbols:
        raise ConfigError("bot.symbols ne smije biti prazan")
    b.symbols = [s.upper().strip() for s in b.symbols]
    if not 1 <= r.max_positions <= 20:
        raise ConfigError("risk.max_positions mora biti između 1 i 20")
    if r.max_notional_usd <= 0 or r.risk_per_trade_usd <= 0:
        raise ConfigError("risk.max_notional_usd i risk.risk_per_trade_usd moraju biti > 0")
    if not 1 <= r.leverage <= 20:
        raise ConfigError("risk.leverage: dopušteno 1–20 (bot namjerno ne dopušta više)")
    if r.margin_type not in ("ISOLATED", "CROSSED"):
        raise ConfigError("risk.margin_type mora biti ISOLATED ili CROSSED")
    if not 0 < r.min_stop_pct <= r.max_stop_pct:
        raise ConfigError("risk.min_stop_pct mora biti > 0 i ≤ risk.max_stop_pct")
    if dfn.lock_mode not in ("gentle", "tight", "halfway", "custom"):
        raise ConfigError("defense.lock_mode: gentle | tight | halfway | custom")
    if not 25 <= dfn.lock_pct <= 90:
        raise ConfigError("defense.lock_pct mora biti između 25 i 90")
    if e.entry_style not in ("maker_only", "maker_then_taker", "taker"):
        raise ConfigError("execution.entry_style: maker_only | maker_then_taker | taker")
    if e.working_type not in ("MARK_PRICE", "CONTRACT_PRICE"):
        raise ConfigError("execution.working_type: MARK_PRICE ili CONTRACT_PRICE")
    if e.maker_attempts < 1 or e.maker_wait_seconds < 2:
        raise ConfigError("execution.maker_attempts ≥ 1 i maker_wait_seconds ≥ 2")
    if cfg.regime.bear_disarm_pct > cfg.regime.bear_arm_pct:
        raise ConfigError("regime.bear_disarm_pct mora biti ≤ regime.bear_arm_pct")
    if cfg.backtest.phases < 1:
        raise ConfigError("backtest.phases mora biti ≥ 1")


def load_config(path: str | Path | None) -> tuple[Config, list[str]]:
    cfg = Config()
    warnings: list[str] = []
    if path:
        p = Path(path)
        if not p.exists():
            raise ConfigError(f"Ne postoji datoteka postavki: {p}")
        with p.open("rb") as fh:
            data = tomllib.load(fh)
        sections = {f.name for f in dataclasses.fields(cfg)}
        for name, values in data.items():
            if name not in sections or not isinstance(values, dict):
                warnings.append(f"nepoznata sekcija [{name}] — zanemarujem")
                continue
            _fill(getattr(cfg, name), values, name, warnings)
    validate(cfg)
    return cfg, warnings
