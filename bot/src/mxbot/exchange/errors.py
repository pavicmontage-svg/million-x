"""Exchange-neutral error types. Callers react to the type, never to message text.

Key rule (spec 6): an order whose fate is unknown (timeout, HTTP 503 "Unknown error",
-1006/-1007) is NEVER resent blindly; it is looked up first.
"""
from __future__ import annotations

from typing import Optional


class ExchangeError(Exception):
    """Base class. `code` is the exchange error code (Binance: negative int)."""

    retriable: bool = False

    def __init__(self, message: str, *, code: Optional[int] = None, http_status: Optional[int] = None,
                 path: str = ""):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.path = path

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.code is not None:
            parts.append(f"code={self.code}")
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        if self.path:
            parts.append(self.path)
        return " | ".join(parts)


class RequestNotSent(ExchangeError):
    """Connection could not be established: the request certainly did not execute."""
    retriable = True


class UnknownExecutionStatus(ExchangeError):
    """Request may or may not have executed (timeout after send, 503 'Unknown error', -1006, -1007)."""


class ServiceUnavailable(ExchangeError):
    """Definite failure (503 'Service Unavailable.' / internal error). Safe to retry with backoff."""
    retriable = True


class RateLimited(ExchangeError):
    """HTTP 429. `retry_after_s` from the Retry-After header."""
    retriable = True

    def __init__(self, message: str, *, retry_after_s: float = 0.0, **kw):
        super().__init__(message, **kw)
        self.retry_after_s = retry_after_s


class IpBanned(ExchangeError):
    """HTTP 418: the IP is banned after ignoring 429s. Stop sending requests."""


class Throttled(ExchangeError):
    """-1008 system overload. Reduce-only/close orders on the normal order endpoint are exempt;
    the algo order endpoint is not listed as exempt, so a stop placement can get this."""


class InvalidSignature(ExchangeError):
    """-1022."""


class TimestampOutsideRecvWindow(ExchangeError):
    """-1021: request rejected before execution; resync time and retry."""
    retriable = True


class OrderWouldImmediatelyTrigger(ExchangeError):
    """-2021: stop level already crossed."""


class ReduceOnlyRejected(ExchangeError):
    """-2022: reduceOnly order rejected (position may already be closed)."""


class OrderNotFound(ExchangeError):
    """-2013 / -2011 unknown order / algo order not found."""


class AlgoOrderRequired(ExchangeError):
    """-4120: conditional order types must go through the Algo Order API."""


class MaxStopOrdersExceeded(ExchangeError):
    """-4045: too many stop orders."""


class PositionModeChangeBlocked(ExchangeError):
    """-4531: UM position mode change blocked by COIN-M positions/orders."""


class InsufficientBalance(ExchangeError):
    """-2019 margin insufficient / -2010 spot insufficient balance."""


class FilterViolation(ExchangeError):
    """Order rejected locally (or by -1013/-4164 etc.) because of symbol filters."""


class NotSupported(ExchangeError):
    """Endpoint not available in this environment (e.g. /sapi on Spot Demo)."""


class LocalSafetyRejection(ExchangeError):
    """Our own pre-trade guard refused the order (fat-finger, live lock, ...)."""


# Binance code -> class. Anything else becomes a plain ExchangeError with the code.
BINANCE_CODE_MAP: dict[int, type[ExchangeError]] = {
    -1000: UnknownExecutionStatus,   # 'unknown error occurred while processing the request'
    -1001: ServiceUnavailable,       # 'internal error; unable to process your request'
    -1006: UnknownExecutionStatus,
    -1007: UnknownExecutionStatus,
    -1008: Throttled,
    -1013: FilterViolation,
    -1021: TimestampOutsideRecvWindow,
    -1022: InvalidSignature,
    -2010: InsufficientBalance,
    -2011: OrderNotFound,
    -2013: OrderNotFound,
    -2019: InsufficientBalance,
    -2021: OrderWouldImmediatelyTrigger,
    -2022: ReduceOnlyRejected,
    -4045: MaxStopOrdersExceeded,
    -4120: AlgoOrderRequired,
    -4164: FilterViolation,
    -4531: PositionModeChangeBlocked,
}

# "No need to change ..." answers to idempotent settings calls - treated as success.
BINANCE_NO_CHANGE_CODES = {-4046, -4059, -4171}
