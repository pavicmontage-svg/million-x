"""Loading stored history into aligned numpy arrays for the backtest."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from ..data.store import dataset_path, read_frame
from ..runtime.clock import INTERVAL_MS


@dataclass
class Bars:
    symbol: str
    interval: str
    open_time: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray
    mo: np.ndarray
    mh: np.ndarray
    ml: np.ndarray
    mc: np.ndarray
    mark_missing: int = 0

    @property
    def tf_ms(self) -> int:
        return INTERVAL_MS[self.interval]

    @property
    def close_time(self) -> np.ndarray:
        return self.open_time + self.tf_ms

    def slice_until(self, end_ms: int) -> "Bars":
        k = int(np.searchsorted(self.open_time, end_ms))
        return Bars(self.symbol, self.interval, *(getattr(self, f)[:k] for f in
                                                  ("open_time", "o", "h", "l", "c", "v", "mo", "mh", "ml", "mc")))


def load_bars(data_dir: str | Path, symbol: str, interval: str, market: str = "um") -> Bars:
    df = read_frame(dataset_path(data_dir, market, "klines", symbol, interval))
    if df is None or df.empty:
        raise FileNotFoundError(f"no klines for {market}/{symbol}/{interval} in {data_dir} (run download-data)")
    df = df.sort_values("open_time").reset_index(drop=True)
    mk = read_frame(dataset_path(data_dir, market, "markPriceKlines", symbol, interval)) if market == "um" else None
    if mk is not None and not mk.empty:
        mk = mk[["open_time", "open", "high", "low", "close"]].rename(
            columns={"open": "mo", "high": "mh", "low": "ml", "close": "mc"})
        df = df.merge(mk, on="open_time", how="left")
    else:
        df["mo"] = np.nan
    missing = int(df["mo"].isna().sum())
    for a, b in (("mo", "open"), ("mh", "high"), ("ml", "low"), ("mc", "close")):
        if a not in df:
            df[a] = np.nan
        df[a] = df[a].fillna(df[b])      # no mark bar -> trade bar (counted in mark_missing)
    f = lambda c: df[c].to_numpy(dtype="float64")
    return Bars(symbol, interval, df["open_time"].to_numpy(dtype="int64"), f("open"), f("high"), f("low"), f("close"),
                f("volume"), f("mo"), f("mh"), f("ml"), f("mc"), missing)


def load_funding(data_dir: str | Path, symbol: str) -> tuple[np.ndarray, np.ndarray]:
    df = read_frame(dataset_path(data_dir, "um", "fundingRate", symbol, None))
    if df is None or df.empty:
        return np.array([], dtype="int64"), np.array([])
    df = df.sort_values("calc_time")
    # settlement timestamps in the archive carry a few ms of jitter: snap to the minute
    t = (df["calc_time"].to_numpy(dtype="int64") // 60_000) * 60_000
    return t, df["funding_rate"].to_numpy(dtype="float64")


def ms(date_str: str) -> int:
    return int(pd.Timestamp(date_str, tz="UTC").value // 1_000_000)
