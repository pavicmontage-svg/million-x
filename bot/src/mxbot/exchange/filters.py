"""Symbol-filter maths with Decimal (no float rounding surprises on tick/step sizes)."""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from math import gcd
from typing import Optional, Union

from .base import SymbolInfo

Num = Union[Decimal, float, int, str]


def D(x: Num) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def _quantize_to_step(value: Decimal, step: Decimal, rounding: str) -> Decimal:
    if step <= 0:
        return value
    units = (value / step).to_integral_value(rounding=rounding)
    return (units * step).quantize(step.normalize()) if step.normalize().as_tuple().exponent < 0 else units * step


def round_qty_down(qty: Num, step: Num) -> Decimal:
    """Quantity is always rounded DOWN (spec 6: never size above the risk budget)."""
    return _quantize_to_step(D(qty), D(step), ROUND_DOWN)


def round_qty_up(qty: Num, step: Num) -> Decimal:
    return _quantize_to_step(D(qty), D(step), ROUND_CEILING)


def round_price(price: Num, tick: Num, mode: str = "nearest") -> Decimal:
    """mode: 'down' (floor), 'up' (ceil) or 'nearest'."""
    rounding = {"down": ROUND_FLOOR, "up": ROUND_CEILING, "nearest": ROUND_HALF_UP}[mode]
    return _quantize_to_step(D(price), D(tick), rounding)


def round_initial_stop(stop: Num, tick: Num, long: bool) -> Decimal:
    """Initial stop is rounded AWAY from the entry (long: down, short: up) so it is never
    tighter than the ATR minimum; position size is then computed from the rounded stop,
    so the money at risk still equals the budget."""
    return round_price(stop, tick, "down" if long else "up")


def round_trailing_stop(stop: Num, tick: Num, long: bool) -> Decimal:
    """Trailing/breakeven stops are rounded toward the ENTRY side of the market move
    (long: down, short: up) so rounding can never move a stop past the computed level
    toward the price; the 'never against the position' max/min rule applies afterwards."""
    return round_price(stop, tick, "down" if long else "up")


def step_lcm(a: Num, b: Num) -> Decimal:
    """Smallest step that is a multiple of both steps (strategy B: equal base quantity on
    spot and perp, rounded to a step both markets accept)."""
    a, b = D(a).normalize(), D(b).normalize()
    exp = min(a.as_tuple().exponent, b.as_tuple().exponent, 0)
    scale = Decimal(10) ** (-exp)
    ia, ib = int(a * scale), int(b * scale)
    lcm = ia * ib // gcd(ia, ib)
    return (Decimal(lcm) / scale).normalize()


def is_multiple(value: Decimal, step: Decimal) -> bool:
    return step <= 0 or (value / step) == (value / step).to_integral_value()


def check_order(info: SymbolInfo, qty: Num, price: Optional[Num], *, market_order: bool,
                reference_price: Optional[Num] = None) -> list[str]:
    """Return a list of filter violations (empty = OK). `reference_price` is the price
    used for the notional check of market orders."""
    q = D(qty)
    problems: list[str] = []
    if market_order:
        step, mn, mx = info.market_step_size or info.step_size, info.market_min_qty, info.market_max_qty
    else:
        step, mn, mx = info.step_size, info.min_qty, info.max_qty
    if q <= 0:
        problems.append("quantity must be > 0")
    if step and not is_multiple(q, step):
        problems.append(f"quantity {q} not a multiple of step {step}")
    if mn and q < mn:
        problems.append(f"quantity {q} below min {mn}")
    if mx and q > mx:
        problems.append(f"quantity {q} above max {mx}")
    p = D(price) if price is not None else (D(reference_price) if reference_price is not None else None)
    if price is not None and info.tick_size and not is_multiple(D(price), info.tick_size):
        problems.append(f"price {price} not a multiple of tick {info.tick_size}")
    if p is not None and info.min_notional and (not market_order or info.apply_min_notional_to_market):
        if q * p < info.min_notional:
            problems.append(f"notional {q * p} below min notional {info.min_notional}")
    return problems
