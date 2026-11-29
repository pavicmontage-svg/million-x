"""Live bar buffers from REST backfill + routed WebSocket klines, with freshness watchdog."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from ..runtime.clock import INTERVAL_MS, now_ms

log = logging.getLogger("mxbot.market")


@dataclass
class BarBuffer:
    symbol: str
    interval: str
    maxlen: int = 3200
    t: list[int] = field(default_factory=list)
    o: list[float] = field(default_factory=list)
    h: list[float] = field(default_factory=list)
    l: list[float] = field(default_factory=list)
    c: list[float] = field(default_factory=list)
    v: list[float] = field(default_factory=list)
    last_update_s: float = 0.0

    @property
    def tf(self) -> int:
        return INTERVAL_MS[self.interval]

    def add(self, open_time: int, o: float, h: float, l: float, c: float, v: float) -> bool:
        """Append a CLOSED bar; returns True if it is new (ignores duplicates / older bars)."""
        self.last_update_s = time.time()
        if self.t and open_time <= self.t[-1]:
            if open_time == self.t[-1]:
                self.o[-1], self.h[-1], self.l[-1], self.c[-1], self.v[-1] = o, h, l, c, v
            return False
        for arr, x in ((self.t, open_time), (self.o, o), (self.h, h), (self.l, l), (self.c, c), (self.v, v)):
            arr.append(x)
            if len(arr) > self.maxlen:
                del arr[0]
        return True

    def add_rest_rows(self, rows: list[list[Any]], now: Optional[int] = None) -> int:
        """Binance kline rows; only bars whose close time has passed are added."""
        now = now or now_ms()
        n = 0
        for r in rows:
            ot = int(r[0])
            if ot + self.tf <= now:
                n += self.add(ot, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
        return n

    def arrays(self) -> tuple[np.ndarray, ...]:
        f = lambda x: np.asarray(x, dtype="float64")
        return np.asarray(self.t, dtype="int64"), f(self.o), f(self.h), f(self.l), f(self.c), f(self.v)

    def gaps(self) -> int:
        if len(self.t) < 2:
            return 0
        d = np.diff(np.asarray(self.t, dtype="int64"))
        return int((d != self.tf).sum())

    def expected_last_open(self, now: Optional[int] = None) -> int:
        now = now or now_ms()
        return (now // self.tf) * self.tf - self.tf

    def is_current(self, now: Optional[int] = None, grace_ms: int = 60_000) -> bool:
        """The last CLOSED bar is in the buffer (allowing `grace_ms` after the close)."""
        now = now or now_ms()
        exp = self.expected_last_open(now)
        if now - (exp + self.tf) < grace_ms:
            exp -= self.tf                       # still within the grace period of the newest close
        return bool(self.t) and self.t[-1] >= exp


async def backfill(futures: Any, buf: BarBuffer, bars: int) -> int:
    """Fetch the last `bars` closed bars via REST (pages of 1500)."""
    end: Optional[int] = None
    rows: list[list[Any]] = []
    while len(rows) < bars:
        chunk = await futures.klines(buf.symbol, buf.interval, end_ms=end, limit=min(1500, bars - len(rows) + 1))
        if not chunk:
            break
        rows = chunk + rows
        end = int(chunk[0][0]) - 1
        if len(chunk) < 2:
            break
    rows.sort(key=lambda r: r[0])
    return buf.add_rest_rows(rows)
