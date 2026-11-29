"""Risk rules as pure functions (spec 6 and 7.1). Used unchanged by the backtest and
by live trading; only the inputs differ."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Optional

from ..config.schema import HARD_MAX_RISK_PER_TRADE_PCT


@dataclass(frozen=True)
class CostModel:
    """Fractions (0.0005 = 0.05 %)."""
    taker: float
    maker: float
    slippage: float
    stop_slippage_mult: float = 2.0

    def entry_cost_per_unit(self, price: float) -> float:
        return price * (self.taker + self.slippage)

    def stop_exit_cost_per_unit(self, price: float) -> float:
        return price * (self.taker + self.slippage * self.stop_slippage_mult)

    def trade_costs_per_unit(self, entry: float, stop: float) -> float:
        """Spec 1: entry fee + exit fee via the stop (taker) + slippage on both ends."""
        return self.entry_cost_per_unit(entry) + self.stop_exit_cost_per_unit(stop)


def cost_model_for(symbol: str, costs_cfg, majors: Iterable[str]) -> CostModel:
    slip_bps = costs_cfg.slippage_bps_major if symbol in set(majors) else costs_cfg.slippage_bps_other
    disc = 1 - costs_cfg.bnb_fee_discount_pct / 100
    return CostModel(taker=costs_cfg.futures_taker_fee_pct / 100 * disc,
                     maker=costs_cfg.futures_maker_fee_pct / 100 * disc,
                     slippage=slip_bps / 10_000, stop_slippage_mult=costs_cfg.stop_slippage_multiplier)


# ---- trade filters (7.1) ------------------------------------------------------------

def cost_fraction_of_r(entry: float, stop: float, cm: CostModel) -> float:
    r = abs(entry - stop)
    return math.inf if r <= 0 else cm.trade_costs_per_unit(entry, stop) / r


def passes_cost_filter(entry: float, stop: float, cm: CostModel, max_fraction: float) -> bool:
    return cost_fraction_of_r(entry, stop, cm) <= max_fraction


def reward_risk(entry: float, stop: float, target: float, cm: CostModel) -> float:
    """(distance to target - costs) / (distance to stop + costs)."""
    c = cm.trade_costs_per_unit(entry, stop)
    return (abs(target - entry) - c) / (abs(entry - stop) + c)


def annualized_funding_pct(rate: float, interval_hours: float) -> float:
    return rate * (24.0 / interval_hours) * 365.0 * 100.0


def funding_paid_apr(side: int, rate: float, interval_hours: float) -> float:
    """APR % the position PAYS (negative = receives). Long pays positive rates."""
    return side * annualized_funding_pct(rate, interval_hours)


def stop_respects_minimum(entry: float, stop: float, atr: float, min_atr_mult: float) -> bool:
    return abs(entry - stop) >= min_atr_mult * atr - 1e-12


# ---- sizing (6) ------------------------------------------------------------------------

def position_size(capital: float, risk_pct: float, entry: float, stop: float, *, step: float = 0.0,
                  risk_multiplier: float = 1.0) -> float:
    """qty = capital * risk% / stop distance, rounded DOWN to the step."""
    if risk_pct > HARD_MAX_RISK_PER_TRADE_PCT:
        raise ValueError("risk above hard limit")
    dist = abs(entry - stop)
    if dist <= 0 or capital <= 0:
        return 0.0
    qty = capital * (risk_pct / 100.0) * risk_multiplier / dist
    if step > 0:
        qty = math.floor(qty / step + 1e-9) * step
    return qty


def sizing_capital(bot_capital: float, capital_cap: float) -> float:
    return min(bot_capital, capital_cap)


@dataclass(frozen=True)
class OpenRisk:
    strategy: str
    symbol: str
    side: int
    risk_cash: float        # loss incl. exit costs if the current stop fires (0 at breakeven or better)
    notional: float = 0.0


def open_risk_cash(side: int, qty: float, entry: float, stop: float, cm: CostModel) -> float:
    loss = (entry - stop) * side * qty + cm.stop_exit_cost_per_unit(stop) * qty
    return max(0.0, loss)


@dataclass(frozen=True)
class PortfolioLimits:
    correlated_same_direction_pct: float = 0.9
    total_open_risk_pct: float = 2.0
    max_effective_leverage: float = 3.0
    fat_finger_max_notional_pct: float = 35.0
    min_free_margin_pct: float = 25.0


def check_portfolio(new: OpenRisk, open_risks: list[OpenRisk], capital: float, limits: PortfolioLimits,
                    *, leverage: float = 3.0, used_margin: float = 0.0, margin_balance: Optional[float] = None
                    ) -> Optional[str]:
    """None if the new A/C position fits all portfolio limits, else the reason."""
    if new.notional > capital * limits.fat_finger_max_notional_pct / 100:
        return "fat_finger"
    if new.notional / capital > limits.max_effective_leverage:
        return "effective_leverage"
    same = sum(r.risk_cash for r in open_risks if r.side == new.side and r.strategy in ("A", "C1", "C2"))
    if same + new.risk_cash > capital * limits.correlated_same_direction_pct / 100 + 1e-9:
        return "correlation_limit"
    total = sum(r.risk_cash for r in open_risks if r.strategy in ("A", "C1", "C2"))
    if total + new.risk_cash > capital * limits.total_open_risk_pct / 100 + 1e-9:
        return "total_open_risk"
    mb = capital if margin_balance is None else margin_balance
    if mb > 0 and (used_margin + new.notional / leverage) > mb * (1 - limits.min_free_margin_pct / 100):
        return "free_margin"
    return None


def liquidation_ok(side: int, entry: float, stop: float, liquidation_price: float, multiple: float = 2.0) -> bool:
    """Distance to liquidation must be >= multiple x distance to stop (A and C)."""
    if liquidation_price <= 0:
        return True    # no liquidation price (fully collateralised)
    return abs(entry - liquidation_price) >= multiple * abs(entry - stop)


def isolated_liquidation_estimate(side: int, entry: float, leverage: float, maint_margin_rate: float = 0.004
                                  ) -> float:
    """Rough isolated-margin liquidation price (backtest only; live reads positionRisk)."""
    return entry * (1 - side * (1 / leverage - maint_margin_rate))
