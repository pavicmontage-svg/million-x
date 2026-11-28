"""Binance request signing.

Since 2026-01 (spot changelog 2025-12-17) the payload must be percent-encoded BEFORE the
signature is computed. We build the query string once with full percent-encoding,
sign exactly that string and send exactly that string, which is valid for both the
spot and the futures REST APIs.
"""
from __future__ import annotations

import hashlib
import hmac
from decimal import Decimal
from typing import Any, Iterable, Mapping
from urllib.parse import quote, urlencode


def fmt_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v.normalize(), "f")
        return s if s != "-0" else "0"
    if isinstance(v, float):
        return fmt_value(Decimal(repr(v)))
    return str(v)


def encode_params(params: Mapping[str, Any] | Iterable[tuple[str, Any]]) -> str:
    items = params.items() if isinstance(params, Mapping) else params
    pairs = [(k, fmt_value(v)) for k, v in items if v is not None]
    return urlencode(pairs, quote_via=quote, safe="")


def hmac_sha256_hex(secret: str, payload: str) -> str:
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def ws_api_signature_payload(params: Mapping[str, Any]) -> str:
    """WebSocket API: all params except `signature`, sorted by key, joined as k=v with '&'
    (no URL encoding)."""
    return "&".join(f"{k}={fmt_value(params[k])}" for k in sorted(params) if k != "signature")
