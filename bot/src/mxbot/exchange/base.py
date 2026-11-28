"""Exchange-neutral data model and interfaces (owner: keep Binance behind an interface so
another exchange can be added for Phase 7 without touching strategies or risk code)."""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Optional, Sequence


class Market(str, Enum):
    FUTURES = "futures"
    SPOT = "spot"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def opposite(self) -> "Side":
        return Side.SELL if self is Side.BUY else Side.BUY


@dataclass(frozen=True)
class SymbolInfo:
    symbol: str
    market: Market
    base_asset: str
    quote_asset: str
    status: str
    tick_size: Decimal
    step_size: Decimal
    min_qty: Decimal
    max_qty: Decimal
    market_step_size: Decimal
    market_min_qty: Decimal
    market_max_qty: Decimal
    min_notional: Decimal
    contract_type: str = ""          # futures: PERPETUAL, CURRENT_QUARTER, TRADIFI_PERPETUAL, ...
    underlying_type: str = ""        # futures: COIN, INDEX, ... (enumeration not documented)
    underlying_sub_type: tuple[str, ...] = ()
    onboard_date_ms: Optional[int] = None
    apply_min_notional_to_market: bool = True
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def trading(self) -> bool:
        return self.status == "TRADING"


@dataclass(frozen=True)
class Position:
    symbol: str
    amount: Decimal                  # signed: >0 long, <0 short (one-way mode)
    entry_price: Decimal
    mark_price: Decimal
    liquidation_price: Decimal
    unrealized_pnl: Decimal
    isolated_margin: Decimal
    position_side: str = "BOTH"
    leverage: Optional[int] = None
    margin_type: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def is_open(self) -> bool:
        return self.amount != 0


@dataclass(frozen=True)
class Order:
    symbol: str
    market: Market
    order_id: str
    client_id: str
    side: Side
    type: str
    status: str                      # NEW, PARTIALLY_FILLED, FILLED, CANCELED, EXPIRED, REJECTED, ...
    orig_qty: Decimal
    executed_qty: Decimal
    avg_price: Decimal
    price: Decimal = Decimal(0)
    reduce_only: bool = False
    expiry_reason: str = ""          # spot: e.g. price-range execution rule
    update_time_ms: int = 0
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def is_final(self) -> bool:
        return self.status in ("FILLED", "CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH")


@dataclass(frozen=True)
class AlgoOrder:
    """Conditional order (stop / take profit) living in the exchange's algo service."""
    symbol: str
    algo_id: str
    client_algo_id: str
    side: Side
    type: str                        # STOP_MARKET, TAKE_PROFIT_MARKET, ...
    status: str                      # NEW, CANCELED, TRIGGERING, TRIGGERED, FINISHED, REJECTED, EXPIRED
    trigger_price: Decimal
    quantity: Decimal
    reduce_only: bool
    close_position: bool
    working_type: str
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def is_active(self) -> bool:
        return self.status in ("NEW", "TRIGGERING")


@dataclass(frozen=True)
class AssetBalance:
    asset: str
    free: Decimal
    locked: Decimal = Decimal(0)
    wallet: Decimal = Decimal(0)
    margin_balance: Decimal = Decimal(0)
    available: Decimal = Decimal(0)
    unrealized_pnl: Decimal = Decimal(0)


@dataclass(frozen=True)
class CommissionRates:
    maker: Decimal
    taker: Decimal


class OrderResolution(str, Enum):
    """Outcome of an order submission whose response was lost."""
    PLACED = "placed"            # the exchange has the order (see Order)
    NOT_FOUND = "not_found"      # repeated lookups: the exchange does not know it
    UNRESOLVED = "unresolved"    # still unknown (lookups failed) - caller must reconcile positions


@dataclass(frozen=True)
class SubmitResult:
    resolution: OrderResolution
    order: Optional[Order] = None
    error: Optional[str] = None


class FuturesExchange(abc.ABC):
    """USD-M perpetual futures operations the bot needs."""

    market = Market.FUTURES

    @abc.abstractmethod
    async def sync_time(self) -> int: ...

    @abc.abstractmethod
    async def symbols(self, refresh: bool = False) -> dict[str, SymbolInfo]: ...

    @abc.abstractmethod
    async def positions(self) -> list[Position]: ...

    @abc.abstractmethod
    async def open_orders(self, symbol: Optional[str] = None) -> list[Order]: ...

    @abc.abstractmethod
    async def open_algo_orders(self, symbol: Optional[str] = None) -> list[AlgoOrder]: ...

    @abc.abstractmethod
    async def balances(self) -> list[AssetBalance]: ...

    @abc.abstractmethod
    async def place_order(self, symbol: str, side: Side, type: str, quantity: Decimal, client_id: str, *,
                          price: Optional[Decimal] = None, reduce_only: bool = False,
                          time_in_force: Optional[str] = None) -> SubmitResult: ...

    @abc.abstractmethod
    async def cancel_order(self, symbol: str, client_id: str) -> Order: ...

    @abc.abstractmethod
    async def cancel_all_orders(self, symbol: str) -> None: ...

    @abc.abstractmethod
    async def place_stop_market(self, symbol: str, side: Side, quantity: Decimal, trigger_price: Decimal,
                                client_algo_id: str, *, working_type: str = "MARK_PRICE",
                                price_protect: bool = False, reduce_only: bool = True) -> AlgoOrder: ...

    @abc.abstractmethod
    async def cancel_algo_order(self, client_algo_id: str) -> None: ...

    @abc.abstractmethod
    async def cancel_all_algo_orders(self, symbol: str) -> None: ...


class SpotExchange(abc.ABC):
    market = Market.SPOT

    @abc.abstractmethod
    async def symbols(self, refresh: bool = False) -> dict[str, SymbolInfo]: ...

    @abc.abstractmethod
    async def balances(self) -> list[AssetBalance]: ...

    @abc.abstractmethod
    async def open_orders(self, symbol: Optional[str] = None) -> list[Order]: ...

    @abc.abstractmethod
    async def place_order(self, symbol: str, side: Side, type: str, quantity: Decimal, client_id: str, *,
                          price: Optional[Decimal] = None, time_in_force: Optional[str] = None) -> SubmitResult: ...


def active_symbols(positions: Sequence[Position]) -> set[str]:
    return {p.symbol for p in positions if p.is_open}
