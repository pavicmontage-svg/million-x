"""Binance JSON -> exchange-neutral dataclasses."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable, Optional

from ..base import AlgoOrder, AssetBalance, Market, Order, Position, Side, SymbolInfo

ZERO = Decimal(0)


def dec(x: Any, default: Decimal = ZERO) -> Decimal:
    if x is None or x == "":
        return default
    try:
        return Decimal(str(x))
    except Exception:
        return default


def _filters(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f.get("filterType", ""): f for f in raw.get("filters", [])}


def symbol_info(raw: dict[str, Any], market: Market) -> SymbolInfo:
    f = _filters(raw)
    pf, lot = f.get("PRICE_FILTER", {}), f.get("LOT_SIZE", {})
    mlot = f.get("MARKET_LOT_SIZE", {}) or lot
    if market == Market.FUTURES:
        min_notional = dec(f.get("MIN_NOTIONAL", {}).get("notional"))
        apply_market = True
    else:
        n = f.get("NOTIONAL") or {}
        mn = f.get("MIN_NOTIONAL") or {}
        min_notional = dec(n.get("minNotional", mn.get("minNotional")))
        apply_market = bool(n.get("applyMinToMarket", mn.get("applyToMarket", True)))
    status = raw.get("status", "")
    return SymbolInfo(
        symbol=raw["symbol"], market=market,
        base_asset=raw.get("baseAsset", ""), quote_asset=raw.get("quoteAsset", ""),
        status=status,
        tick_size=dec(pf.get("tickSize")), step_size=dec(lot.get("stepSize")),
        min_qty=dec(lot.get("minQty")), max_qty=dec(lot.get("maxQty")),
        market_step_size=dec(mlot.get("stepSize")), market_min_qty=dec(mlot.get("minQty")),
        market_max_qty=dec(mlot.get("maxQty")),
        min_notional=min_notional,
        contract_type=raw.get("contractType", ""),
        underlying_type=raw.get("underlyingType", ""),
        underlying_sub_type=tuple(raw.get("underlyingSubType") or ()),
        onboard_date_ms=raw.get("onboardDate"),
        apply_min_notional_to_market=apply_market,
        raw=raw,
    )


def is_whitelisted_perp(info: SymbolInfo, contract_types: Iterable[str], underlying_types: Iterable[str],
                        quote_asset: str = "USDT") -> bool:
    """Crypto perps only (owner decision): contractType PERPETUAL and underlyingType COIN.
    TRADIFI_PERPETUAL (stocks, FX, ...) and index perps are excluded."""
    return (info.market == Market.FUTURES and info.trading
            and info.contract_type in set(contract_types)
            and info.underlying_type in set(underlying_types)
            and info.quote_asset == quote_asset)


def order(raw: dict[str, Any], market: Market) -> Order:
    executed = dec(raw.get("executedQty"))
    avg = dec(raw.get("avgPrice"))
    if not avg and market == Market.SPOT and executed:
        quote = dec(raw.get("cummulativeQuoteQty"))
        avg = quote / executed if quote else ZERO
    return Order(
        symbol=raw.get("symbol", ""), market=market, order_id=str(raw.get("orderId", "")),
        client_id=raw.get("clientOrderId") or raw.get("origClientOrderId") or "",
        side=Side(raw.get("side", "BUY")), type=raw.get("type", raw.get("origType", "")),
        status=raw.get("status", ""), orig_qty=dec(raw.get("origQty")), executed_qty=executed,
        avg_price=avg, price=dec(raw.get("price")), reduce_only=bool(raw.get("reduceOnly", False)),
        expiry_reason=str(raw.get("expiryReason") or ""),
        update_time_ms=int(raw.get("updateTime") or raw.get("transactTime") or raw.get("time") or 0),
        raw=raw,
    )


def algo_order(raw: dict[str, Any]) -> AlgoOrder:
    return AlgoOrder(
        symbol=raw.get("symbol", ""), algo_id=str(raw.get("algoId", "")),
        client_algo_id=raw.get("clientAlgoId", ""), side=Side(raw.get("side", "SELL")),
        type=raw.get("orderType") or raw.get("type") or "",
        status=raw.get("algoStatus") or raw.get("status") or "",
        trigger_price=dec(raw.get("triggerPrice")), quantity=dec(raw.get("quantity")),
        reduce_only=_truthy(raw.get("reduceOnly")), close_position=_truthy(raw.get("closePosition")),
        working_type=raw.get("workingType", ""), raw=raw,
    )


def _truthy(v: Any) -> bool:
    return v is True or (isinstance(v, str) and v.lower() == "true")


def position(raw: dict[str, Any]) -> Position:
    lev: Optional[int] = None
    if raw.get("leverage") not in (None, ""):
        lev = int(Decimal(str(raw["leverage"])))
    return Position(
        symbol=raw["symbol"], amount=dec(raw.get("positionAmt")), entry_price=dec(raw.get("entryPrice")),
        mark_price=dec(raw.get("markPrice")), liquidation_price=dec(raw.get("liquidationPrice")),
        unrealized_pnl=dec(raw.get("unRealizedProfit", raw.get("unrealizedProfit"))),
        isolated_margin=dec(raw.get("isolatedMargin")), position_side=raw.get("positionSide", "BOTH"),
        leverage=lev, margin_type=(raw.get("marginType") or None), raw=raw,
    )


def futures_assets(account: dict[str, Any]) -> list[AssetBalance]:
    out = []
    for a in account.get("assets", []):
        out.append(AssetBalance(
            asset=a["asset"], free=dec(a.get("availableBalance")), wallet=dec(a.get("walletBalance")),
            margin_balance=dec(a.get("marginBalance")), available=dec(a.get("availableBalance")),
            unrealized_pnl=dec(a.get("unrealizedProfit")),
        ))
    return out


def spot_balances(account: dict[str, Any]) -> list[AssetBalance]:
    out = []
    for b in account.get("balances", []):
        free, locked = dec(b.get("free")), dec(b.get("locked"))
        out.append(AssetBalance(asset=b["asset"], free=free, locked=locked, wallet=free + locked,
                                margin_balance=free + locked, available=free))
    return out
