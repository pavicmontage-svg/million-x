"""Kill switch (spec 6): cancel every order (regular + algo) on every symbol, close every
position with reduceOnly orders, verify via REST, mark the bot as killed. Runs inside
the bot (drawdown -15 %) or as a separate process (`mxbot kill`)."""
from __future__ import annotations

import logging
from typing import Any

from ..exchange.base import Side
from ..exchange.errors import ExchangeError, ReduceOnlyRejected
from ..exchange.ids import BOT_PREFIX, make_client_id
from ..runtime.clock import now_ms

log = logging.getLogger("mxbot.kill")
KILLED_KEY = "killed"


async def kill_all(futures: Any, store: Any, notifier: Any, reason: str) -> dict[str, Any]:
    report: dict[str, Any] = {"reason": reason, "closed": [], "errors": []}
    symbols: set[str] = set()
    try:
        symbols |= {p.symbol for p in await futures.positions() if p.is_open}
        symbols |= {o.symbol for o in await futures.open_orders()}
        symbols |= {a.symbol for a in await futures.open_algo_orders()}
    except ExchangeError as e:
        report["errors"].append(f"listing: {e}")
    for sym in sorted(symbols):
        try:
            await futures.cancel_everything(sym)
        except ExchangeError as e:
            report["errors"].append(f"{sym} cancel: {e}")
        try:
            amt = await futures.position_amount(sym)
            if amt != 0:
                cid = make_client_id(BOT_PREFIX, "KILL", sym, now_ms() % 10 ** 9)
                await futures.place_order(sym, Side.SELL if amt > 0 else Side.BUY, "MARKET", abs(amt), cid,
                                          reduce_only=True)
                report["closed"].append(sym)
        except ReduceOnlyRejected:
            pass
        except ExchangeError as e:
            report["errors"].append(f"{sym} close: {e}")
    # verify
    try:
        left_pos = [p.symbol for p in await futures.positions() if p.is_open]
        left_orders = len(await futures.open_orders()) + len(await futures.open_algo_orders())
    except ExchangeError as e:
        left_pos, left_orders = ["?"], -1
        report["errors"].append(f"verify: {e}")
    report["left_positions"], report["left_orders"] = left_pos, left_orders
    report["clean"] = not left_pos and left_orders == 0
    store.set_meta(KILLED_KEY, reason)
    store.audit("kill_switch", report)
    await notifier.send(f"KILL SWITCH ({reason}). Zatvoreno: {report['closed'] or '-'}; "
                        f"{'račun je čist' if report['clean'] else 'PROVJERI RUČNO: ' + str(report)}", "critical")
    return report
