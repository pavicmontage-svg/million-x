"""Validated bot configuration (docs/BOT_SPEC.md sections 6-11).

Defaults equal the spec. ``config/settings.yaml`` repeats every default so the
owner can see and edit them; ``tests/test_config.py`` keeps the two in sync.

Hard limits below are enforced in code and cannot be raised from the config file.
pydantic 1.10 is used on purpose: it is pure Python and runs inside the Android
app (Chaquopy has no pydantic-core build).
"""
from __future__ import annotations

from datetime import datetime, time
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, root_validator, validator

# ---- hard limits (spec section 6) -------------------------------------------
HARD_MAX_RISK_PER_TRADE_PCT = 1.0
HARD_MAX_LEVERAGE_A_C = 3
HARD_MAX_LEVERAGE_B_SHORT = 2
HARD_MAX_EFFECTIVE_LEVERAGE = 3.0
MAX_CONDITIONAL_ORDERS_PER_POSITION = 3


def _check_risk_and_leverage(risk_pct: float, leverage: int, max_leverage: int) -> None:
    if risk_pct > HARD_MAX_RISK_PER_TRADE_PCT:
        raise ValueError(f"risk_per_trade_pct {risk_pct} above hard limit {HARD_MAX_RISK_PER_TRADE_PCT}")
    if leverage > max_leverage:
        raise ValueError(f"leverage {leverage} above hard limit {max_leverage}")


class Mode(str, Enum):
    PAPER = "paper"
    DEMO = "demo"
    LIVE = "live"


class StrictModel(BaseModel):
    class Config:
        extra = "forbid"
        validate_assignment = True
        allow_mutation = True


class GeneralConfig(StrictModel):
    mode: Mode = Mode.DEMO
    # Base for position sizing = min(bot capital, capital_cap). Owner: 5000 USDT for demo.
    capital_cap_usdt: float = Field(5000.0, gt=0)
    report_timezone: str = "Europe/Zagreb"
    data_dir: str = "data"
    db_path: str = "data/mxbot.sqlite"
    log_dir: str = "data/logs"
    report_dir: str = "data/reports"
    lock_path: str = "data/mxbot.lock"

    @validator("mode")
    def _live_locked(cls, v: Mode) -> Mode:
        if v == Mode.LIVE:
            raise ValueError("live mode is locked until the owner approves Phase 7")
        return v


class EndpointSet(StrictModel):
    futures_rest: str
    futures_ws: str
    spot_rest: str
    spot_ws_api: str
    spot_ws_stream: str
    # Wallet (/sapi) host. Not documented for Spot Demo Mode; the integration test probes it.
    sapi_rest: str


class ExchangeConfig(StrictModel):
    name: str = "binance"
    demo: EndpointSet = EndpointSet(
        futures_rest="https://demo-fapi.binance.com",
        futures_ws="wss://demo-fstream.binance.com",
        spot_rest="https://demo-api.binance.com",
        spot_ws_api="wss://demo-ws-api.binance.com/ws-api/v3",
        spot_ws_stream="wss://demo-stream.binance.com",
        sapi_rest="https://demo-api.binance.com",
    )
    live: EndpointSet = EndpointSet(
        futures_rest="https://fapi.binance.com",
        futures_ws="wss://fstream.binance.com",
        spot_rest="https://api.binance.com",
        spot_ws_api="wss://ws-api.binance.com/ws-api/v3",
        spot_ws_stream="wss://stream.binance.com:9443",
        sapi_rest="https://api.binance.com",
    )
    recv_window_ms: int = Field(5000, ge=1000, le=60000)
    http_timeout_s: float = Field(10.0, gt=0)
    # Throttle new requests when the used weight passes this fraction of the limit.
    max_weight_fraction: float = Field(0.8, gt=0, le=1)
    # After a timeout / HTTP 503 "unknown": how often to look the order up before giving up.
    unknown_status_queries: int = Field(5, ge=1, le=20)
    unknown_status_query_delay_s: float = Field(1.0, ge=0)
    # Universe whitelist (crypto USD-M perpetuals only; TradFi perps are excluded).
    allowed_contract_types: List[str] = ["PERPETUAL"]
    allowed_underlying_types: List[str] = ["COIN"]
    quote_asset: str = "USDT"


class BrakesConfig(StrictModel):
    max_orders_per_minute: int = Field(30, ge=1)
    max_entries_per_symbol_day_a: int = Field(2, ge=0)
    max_entries_per_symbol_day_c: int = Field(4, ge=0)
    max_daily_fee_pct: float = Field(0.3, ge=0)
    max_consecutive_api_errors: int = Field(5, ge=1)


class RiskConfig(StrictModel):
    max_effective_leverage: float = Field(3.0, gt=0)
    # Liquidation must be at least this multiple of the stop distance away (A and C).
    liquidation_distance_multiple: float = Field(2.0, ge=1)
    fat_finger_max_notional_pct: float = Field(35.0, gt=0)
    correlated_same_direction_risk_pct: float = Field(0.9, gt=0)
    total_open_risk_pct: float = Field(2.0, gt=0)
    b_per_symbol_notional_pct: float = Field(8.0, gt=0)
    b_max_symbols: int = Field(5, ge=0)
    b_total_notional_pct: float = Field(30.0, gt=0)
    min_free_margin_pct: float = Field(25.0, ge=0, lt=100)
    daily_loss_limit_pct: float = Field(2.0, gt=0)
    loss_streak_trades: int = Field(3, ge=1)
    loss_streak_pause_hours: float = Field(24.0, gt=0)
    drawdown_half_risk_pct: float = Field(10.0, gt=0)
    drawdown_half_risk_recover_pct: float = Field(5.0, gt=0)
    drawdown_kill_pct: float = Field(15.0, gt=0)
    # Owner decision (Phase 0): after `restart --reset-peak` risk stays halved until
    # capital is this % above its value at restart; earlier only by owner command.
    restart_half_risk_until_gain_pct: float = Field(5.0, gt=0)
    stop_confirm_timeout_s: float = Field(10.0, gt=0, le=30)
    reconcile_interval_s: float = Field(300.0, gt=0)
    data_stale_s: float = Field(60.0, gt=0)
    candle_late_s: float = Field(60.0, gt=0)
    brakes: BrakesConfig = BrakesConfig()

    @root_validator(skip_on_failure=True)
    def _ordering(cls, v: dict) -> dict:
        if v["max_effective_leverage"] > HARD_MAX_EFFECTIVE_LEVERAGE:
            raise ValueError(f"max_effective_leverage above hard limit {HARD_MAX_EFFECTIVE_LEVERAGE}")
        if not v["drawdown_half_risk_recover_pct"] < v["drawdown_half_risk_pct"] < v["drawdown_kill_pct"]:
            raise ValueError("need drawdown_half_risk_recover_pct < drawdown_half_risk_pct < drawdown_kill_pct")
        if v["correlated_same_direction_risk_pct"] > v["total_open_risk_pct"]:
            raise ValueError("correlated risk limit cannot exceed total open risk limit")
        return v


class ExecutionConfig(StrictModel):
    stop_working_type: str = "MARK_PRICE"
    stop_price_protect: bool = False
    # "limit" = reduceOnly maker limit order, "algo" = TAKE_PROFIT_MARKET algo order.
    take_profit_mode: str = "limit"
    # A new stop level must be on the protective side of mark price by at least this buffer,
    # otherwise exit immediately with a reduceOnly market order (spec 7.2 point 6).
    stop_cross_buffer_bps: float = Field(5.0, ge=0)
    major_symbols: List[str] = ["BTCUSDT", "ETHUSDT"]
    max_entry_slippage_bps_major: float = Field(5.0, gt=0)
    max_entry_slippage_bps_other: float = Field(10.0, gt=0)
    funding_entry_max_apr_pct: float = Field(50.0, gt=0)
    funding_exit_apr_pct: float = Field(100.0, gt=0)
    funding_exit_consecutive: int = Field(2, ge=1)

    @validator("stop_working_type")
    def _wt(cls, v: str) -> str:
        if v not in ("MARK_PRICE", "CONTRACT_PRICE"):
            raise ValueError("stop_working_type must be MARK_PRICE or CONTRACT_PRICE")
        return v

    @validator("take_profit_mode")
    def _tp(cls, v: str) -> str:
        if v not in ("limit", "algo"):
            raise ValueError("take_profit_mode must be 'limit' or 'algo'")
        return v


class CostsConfig(StrictModel):
    """Backtest cost model (spec 10). Live trading always uses the API's real rates."""
    futures_maker_fee_pct: float = Field(0.02, ge=0)
    futures_taker_fee_pct: float = Field(0.05, ge=0)
    spot_fee_pct: float = Field(0.10, ge=0)
    bnb_fee_discount_pct: float = Field(0.0, ge=0, le=100)
    slippage_bps_major: float = Field(2.0, ge=0)
    slippage_bps_other: float = Field(5.0, ge=0)
    stop_slippage_multiplier: float = Field(2.0, ge=1)


class RegimeConfig(StrictModel):
    timeframe: str = "4h"
    adx_period: int = Field(14, ge=2)
    trend_adx_min: float = 25.0
    range_adx_max: float = 20.0
    ema_fast: int = Field(50, ge=2)
    ema_slow: int = Field(200, ge=2)
    neutral_allows_c2_half_risk: bool = False

    @root_validator(skip_on_failure=True)
    def _check(cls, v: dict) -> dict:
        if v["range_adx_max"] > v["trend_adx_min"]:
            raise ValueError("range_adx_max must be <= trend_adx_min")
        if v["ema_fast"] >= v["ema_slow"]:
            raise ValueError("ema_fast must be < ema_slow")
        return v


class TimeStop(StrictModel):
    # Owner decision (Phase 0): applies only to the first `bars` candles; once one close
    # reaches `min_r`, the time stop is permanently disarmed for that trade.
    bars: int = Field(..., ge=1)
    min_r: float = 0.5


class StrategyAConfig(StrictModel):
    enabled: bool = False
    symbols: List[str] = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    timeframe: str = "4h"
    risk_per_trade_pct: float = Field(0.4, gt=0)
    leverage: int = Field(3, ge=1)
    donchian_period: int = Field(20, ge=2)
    volume_lookback: int = Field(20, ge=1)
    volume_multiple: float = Field(1.2, gt=0)
    atr_period: int = Field(14, ge=2)
    atr_percentile_lookback_days: int = Field(365, ge=30)
    atr_percentile_max: float = Field(90.0, gt=0, le=100)
    initial_stop_atr: float = Field(2.0, gt=0)
    min_stop_atr: float = Field(1.5, gt=0)
    max_cost_fraction_of_r: float = Field(0.10, gt=0, lt=1)
    breakeven_r: Optional[float] = 1.0
    partial_tp_r: float = Field(2.0, gt=0)
    partial_tp_fraction: float = Field(0.33, gt=0, lt=1)
    chandelier_k: float = Field(3.0, gt=0)
    chandelier_atr_period: int = Field(22, ge=2)
    time_stop: Optional[TimeStop] = TimeStop(bars=20)
    use_adx_in_regime: bool = True

    @root_validator(skip_on_failure=True)
    def _check(cls, v: dict) -> dict:
        _check_risk_and_leverage(v["risk_per_trade_pct"], v["leverage"], HARD_MAX_LEVERAGE_A_C)
        if v["initial_stop_atr"] < v["min_stop_atr"]:
            raise ValueError("initial_stop_atr must be >= min_stop_atr")
        return v


class C1Config(StrictModel):
    enabled: bool = False
    min_rr: float = Field(1.5, gt=0)
    setup_max_bars: int = Field(8, ge=1)
    tp_r: float = Field(2.0, gt=0)
    tp_fraction: float = Field(0.5, gt=0, le=1)
    chandelier_k: float = Field(2.0, gt=0)
    chandelier_atr_period: int = Field(14, ge=2)
    breakeven_r: Optional[float] = 1.0
    time_stop: Optional[TimeStop] = TimeStop(bars=16)
    exit_closes_below_vwap: int = Field(2, ge=1)


class C2Config(StrictModel):
    enabled: bool = False
    min_rr: float = Field(1.2, gt=0)
    band_sigma: float = Field(2.0, gt=0)
    trend_day_max_consecutive: int = Field(6, ge=1)
    breakeven_r: Optional[float] = 1.0
    time_stop: Optional[TimeStop] = TimeStop(bars=8)
    macro_blackout_minutes: int = Field(30, ge=0)
    # UTC timestamps of macro events (FOMC, CPI, ...), maintained by the owner.
    macro_events_utc: List[datetime] = []


class StrategyCConfig(StrictModel):
    enabled: bool = False
    symbols: List[str] = ["BTCUSDT", "ETHUSDT"]
    timeframe: str = "15m"
    vwap_source_timeframe: str = "1m"
    risk_per_trade_pct: float = Field(0.2, gt=0)
    leverage: int = Field(3, ge=1)
    atr_period: int = Field(14, ge=2)
    min_stop_atr: float = Field(1.0, gt=0)
    stop_atr_buffer: float = Field(0.3, ge=0)
    max_cost_fraction_of_r: float = Field(0.20, gt=0, lt=1)
    volume_lookback: int = Field(20, ge=1)
    no_entry_first_minutes: int = Field(60, ge=0)
    no_entry_after_utc: time = time(22, 0)
    force_close_utc: time = time(23, 55)
    c1: C1Config = C1Config()
    c2: C2Config = C2Config()

    @root_validator(skip_on_failure=True)
    def _check(cls, v: dict) -> dict:
        _check_risk_and_leverage(v["risk_per_trade_pct"], v["leverage"], HARD_MAX_LEVERAGE_A_C)
        if v["no_entry_after_utc"] >= v["force_close_utc"]:
            raise ValueError("no_entry_after_utc must be before force_close_utc")
        return v


class StrategyBConfig(StrictModel):
    enabled: bool = False
    min_perp_quote_volume_24h: float = Field(50e6, ge=0)
    min_spot_quote_volume_24h: float = Field(10e6, ge=0)
    min_listing_days: int = Field(60, ge=0)
    excluded_base_assets: List[str] = [
        "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USD1", "EUR", "EURI", "AEUR", "PYUSD", "RLUSD",
    ]
    entry_avg_apr_72h_min_pct: float = Field(25.0, gt=0)
    entry_last_apr_min_pct: float = Field(15.0, gt=0)
    planned_holding_days: float = Field(14.0, gt=0)
    funding_decay_assumption: float = Field(0.5, gt=0, le=1)
    cost_cover_multiple: float = Field(1.5, ge=1)
    max_perp_discount_pct: float = Field(0.1, ge=0)
    max_slippage_bps: float = Field(10.0, gt=0)
    entry_slices: int = Field(5, ge=1)
    second_leg_timeout_s: float = Field(5.0, gt=0)
    max_net_delta_pct: float = Field(2.0, gt=0)
    short_leverage: int = Field(2, ge=1)
    protective_stop_pct: float = Field(20.0, gt=0)
    margin_add_trigger_pct: float = Field(10.0, gt=0)
    adl_reduce_quantile: int = Field(4, ge=0, le=4)
    exit_avg_apr_24h_max_pct: float = Field(5.0, ge=0)
    min_holding_hours: float = Field(24.0, ge=0)

    @root_validator(skip_on_failure=True)
    def _check(cls, v: dict) -> dict:
        if v["short_leverage"] > HARD_MAX_LEVERAGE_B_SHORT:
            raise ValueError(f"B short leverage above hard limit {HARD_MAX_LEVERAGE_B_SHORT}")
        if v["margin_add_trigger_pct"] >= v["protective_stop_pct"]:
            raise ValueError("margin_add_trigger_pct must be below protective_stop_pct")
        return v


class MaintenanceWindow(StrictModel):
    start_utc: datetime
    end_utc: datetime
    note: str = ""

    @root_validator(skip_on_failure=True)
    def _check(cls, v: dict) -> dict:
        if v["end_utc"] <= v["start_utc"]:
            raise ValueError("maintenance window must end after it starts")
        return v


class MonitoringConfig(StrictModel):
    telegram_enabled: bool = True
    daily_report_utc: time = time(0, 5)
    heartbeat_interval_s: float = Field(60.0, gt=0)
    heartbeat_timeout_minutes: float = Field(10.0, gt=0)


class Settings(StrictModel):
    general: GeneralConfig = GeneralConfig()
    exchange: ExchangeConfig = ExchangeConfig()
    risk: RiskConfig = RiskConfig()
    execution: ExecutionConfig = ExecutionConfig()
    costs: CostsConfig = CostsConfig()
    regime: RegimeConfig = RegimeConfig()
    strategy_a: StrategyAConfig = StrategyAConfig()
    strategy_b: StrategyBConfig = StrategyBConfig()
    strategy_c: StrategyCConfig = StrategyCConfig()
    maintenance_windows: List[MaintenanceWindow] = []
    monitoring: MonitoringConfig = MonitoringConfig()

    # A and C may share symbols (the symbol-ownership rule decides at runtime);
    # B's universe excludes A and C symbols when it is built.

    def endpoints(self) -> EndpointSet:
        return self.exchange.live if self.general.mode == Mode.LIVE else self.exchange.demo

