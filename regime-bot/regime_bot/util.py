"""Sitne pomoćne funkcije: zaokruživanje na korak burze, vrijeme, logiranje."""
from __future__ import annotations

import logging
import sys
import time
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal
from pathlib import Path

INTERVAL_MINUTES = {"15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240}


def d(x) -> Decimal:
    """Pretvori broj u Decimal preko stringa (bez float artefakata)."""
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


def step_decimals(step) -> int:
    s = d(step).normalize()
    return max(0, -s.as_tuple().exponent)


def round_step(value, step, mode: str = "down") -> Decimal:
    """Zaokruži vrijednost na višekratnik koraka (tickSize / stepSize)."""
    s = d(step)
    if s == 0:
        return d(value)
    rounding = {"down": ROUND_DOWN, "up": ROUND_UP, "nearest": ROUND_HALF_UP}[mode]
    n = (d(value) / s).to_integral_value(rounding=rounding)
    return (n * s).quantize(Decimal(1).scaleb(-step_decimals(s)))


def fmt(x) -> str:
    """Decimal/float u string kakav Binance prihvaća (bez eksponenta)."""
    return format(d(x), "f")


def now_ms() -> int:
    return int(time.time() * 1000)


def utc_day(ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ms / 1000))


def utc_str(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ms / 1000))


def hours_str(ms: int) -> str:
    h = ms / 3_600_000
    if h < 1:
        return f"{int(ms / 60_000)}m"
    return f"{h:.1f}h"


def setup_logging(state_dir: Path, verbose: bool = False) -> logging.Logger:
    # Windows konzola ponekad ne zna ispisati č/ć/š/ž
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    state_dir.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("regime_bot")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear()
    fmt_ = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt_)
    fh = logging.FileHandler(state_dir / "bot.log", encoding="utf-8")
    fh.setFormatter(fmt_)
    log.addHandler(sh)
    log.addHandler(fh)
    return log
