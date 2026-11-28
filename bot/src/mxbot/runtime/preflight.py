"""Startup gate (owner request, Phase 1): if the account holds positions or orders the
bot did not open, the bot does not trade and sends a warning.

Ownership comes from the bot's own SQLite records, never from id prefixes alone: an
order that merely looks like ours ("mxb-...") but is not in the database is foreign.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from ..exchange.base import AlgoOrder, Market, Order, Position
from ..exchange.ids import BOT_PREFIX, TEST_PREFIX

log = logging.getLogger("mxbot.preflight")


@dataclass
class ForeignActivity:
    futures_positions: list[Position] = field(default_factory=list)
    futures_orders: list[Order] = field(default_factory=list)
    futures_algo_orders: list[AlgoOrder] = field(default_factory=list)
    spot_orders: list[Order] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """True only when everything was checked and nothing foreign was found."""
        return not (self.futures_positions or self.futures_orders or self.futures_algo_orders
                    or self.spot_orders or self.errors)

    def lines(self) -> list[str]:
        out: list[str] = []
        for p in self.futures_positions:
            out.append(f"futures pozicija {p.symbol} {p.amount} @ {p.entry_price}")
        for o in self.futures_orders:
            out.append(f"futures nalog {o.symbol} {o.side.value} {o.type} {o.orig_qty} id={o.client_id or o.order_id}"
                       + _hint(o.client_id))
        for a in self.futures_algo_orders:
            out.append(f"futures algo nalog {a.symbol} {a.side.value} {a.type} @ {a.trigger_price}"
                       f" id={a.client_algo_id or a.algo_id}" + _hint(a.client_algo_id))
        for o in self.spot_orders:
            out.append(f"spot nalog {o.symbol} {o.side.value} {o.type} {o.orig_qty} id={o.client_id or o.order_id}"
                       + _hint(o.client_id))
        for e in self.errors:
            out.append(f"provjera nije uspjela: {e}")
        return out

    def summary(self) -> str:
        if self.clean:
            return "Račun je čist: nema pozicija ni naloga koje bot nije otvorio."
        head = ("Na računu postoje pozicije ili nalozi koje bot NIJE otvorio (ili provjera nije uspjela). "
                "Bot NE trguje dok se to ne riješi.")
        return head + "\n- " + "\n- ".join(self.lines())

    def to_dict(self) -> dict[str, Any]:
        return {"clean": self.clean, "items": self.lines()}


def _hint(cid: str) -> str:
    if cid.startswith(TEST_PREFIX + "-"):
        return " (ostatak integracijskog testa)"
    if cid.startswith(BOT_PREFIX + "-"):
        return " (izgleda kao nalog bota, ali ga nema u bazi bota)"
    return ""


def find_foreign(*, positions: Sequence[Position], futures_orders: Sequence[Order],
                 futures_algo_orders: Sequence[AlgoOrder], spot_orders: Sequence[Order],
                 owned_client_ids: set[str], owned_positions: set[tuple[str, str]],
                 errors: Sequence[str] = ()) -> ForeignActivity:
    fa = ForeignActivity(errors=list(errors))
    fa.futures_positions = [p for p in positions
                            if p.is_open and (Market.FUTURES.value, p.symbol) not in owned_positions]
    fa.futures_orders = [o for o in futures_orders if o.client_id not in owned_client_ids]
    fa.futures_algo_orders = [a for a in futures_algo_orders if a.client_algo_id not in owned_client_ids]
    fa.spot_orders = [o for o in spot_orders if o.client_id not in owned_client_ids]
    return fa


async def check_account(futures: Any, spot: Optional[Any], store: Any, *, include_spot: bool = True) -> ForeignActivity:
    """Read everything from the exchange (the source of truth) and compare with the DB."""
    errors: list[str] = []

    async def _get(label: str, coro: Any) -> list:
        try:
            return list(await coro)
        except Exception as e:  # any failure means we cannot prove the account is clean
            errors.append(f"{label}: {type(e).__name__}: {e}")
            return []

    positions = await _get("futures positions", futures.positions())
    f_orders = await _get("futures open orders", futures.open_orders())
    f_algos = await _get("futures algo orders", futures.open_algo_orders())
    s_orders = await _get("spot open orders", spot.open_orders()) if (include_spot and spot is not None) else []
    owned = store.owned_open_positions()
    return find_foreign(positions=positions, futures_orders=f_orders, futures_algo_orders=f_algos,
                        spot_orders=s_orders, owned_client_ids=store.owned_client_ids(),
                        owned_positions=set(owned.keys()), errors=errors)


async def startup_gate(futures: Any, spot: Optional[Any], store: Any, notifier: Any) -> ForeignActivity:
    """Run at every start. Returns the result; trading is allowed only if `.clean`."""
    fa = await check_account(futures, spot, store)
    store.audit("startup_foreign_check", fa.to_dict())
    if fa.clean:
        log.info("startup check: account clean")
    else:
        log.warning("startup check: foreign activity -> trading blocked: %s", fa.lines())
        await notifier.send(fa.summary(), "warning")
    return fa
