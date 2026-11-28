"""Time helpers. All code works in UTC milliseconds; reports also show Europe/Zagreb."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
MINUTE_MS = 60_000
HOUR_MS = 3_600_000
DAY_MS = 86_400_000

INTERVAL_MS = {
    "1m": MINUTE_MS, "3m": 3 * MINUTE_MS, "5m": 5 * MINUTE_MS, "15m": 15 * MINUTE_MS, "30m": 30 * MINUTE_MS,
    "1h": HOUR_MS, "2h": 2 * HOUR_MS, "4h": 4 * HOUR_MS, "6h": 6 * HOUR_MS, "8h": 8 * HOUR_MS,
    "12h": 12 * HOUR_MS, "1d": DAY_MS,
}


def now_ms() -> int:
    return int(time.time() * 1000)


def ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def dt_to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def fmt_dual(ms: int, local_tz: str = "Europe/Zagreb") -> str:
    """'2026-11-28 20:00 UTC (21:00 Europe/Zagreb)' for reports."""
    d = ms_to_dt(ms)
    loc = d.astimezone(ZoneInfo(local_tz))
    return f"{d:%Y-%m-%d %H:%M:%S} UTC ({loc:%H:%M:%S} {local_tz})"
