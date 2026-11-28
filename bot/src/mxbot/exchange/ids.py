"""Deterministic client order IDs.

Binance: newClientOrderId / clientAlgoId must match ^[.A-Z:/a-z0-9_-]{1,36}$ and are
unique only among OPEN orders, so a filled market entry could be sent again with the
same id. The entry-intent table (SQLite) is what prevents duplicates; the id lets us
find the order after a lost response.
"""
from __future__ import annotations

import hashlib
import re

BOT_PREFIX = "mxb"      # orders of the trading bot
TEST_PREFIX = "mxt"     # orders of the demo integration test
_VALID = re.compile(r"^[.A-Z:/a-z0-9_-]{1,36}$")
_CLEAN = re.compile(r"[^A-Za-z0-9_-]")


def make_client_id(prefix: str, *parts: object) -> str:
    """'mxb-A-BTCUSDT-1764316800000-entry' style id, hashed when longer than 36 chars."""
    raw = "-".join([prefix, *(_CLEAN.sub("", str(p)) for p in parts)])
    if len(raw) <= 36:
        cid = raw
    else:
        digest = hashlib.sha256(raw.encode()).hexdigest()[:36 - len(prefix) - 1]
        cid = f"{prefix}-{digest}"
    assert _VALID.match(cid), cid
    return cid


def is_valid_client_id(cid: str) -> bool:
    return bool(_VALID.match(cid))


def is_bot_id(cid: str) -> bool:
    return cid.startswith(BOT_PREFIX + "-")


def is_test_id(cid: str) -> bool:
    return cid.startswith(TEST_PREFIX + "-")
