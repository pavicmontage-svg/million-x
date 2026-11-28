"""Local storage of historical frames: parquet (pyarrow) or, where pyarrow is missing
(Android/Chaquopy), compressed numpy .npz. Readers accept either."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd


def has_parquet() -> bool:
    try:
        import pyarrow  # noqa: F401
        return True
    except ImportError:
        return False


def dataset_path(data_dir: str | Path, market: str, kind: str, symbol: str, interval: Optional[str]) -> Path:
    """data/<market>/<kind>/<interval>/<SYMBOL> (no extension)."""
    parts = [str(data_dir), market, kind] + ([interval] if interval else []) + [symbol]
    return Path(*parts)


def write_frame(df: pd.DataFrame, base: Path) -> Path:
    base.parent.mkdir(parents=True, exist_ok=True)
    if has_parquet():
        p = base.with_suffix(".parquet")
        df.to_parquet(p, index=False)
    else:
        p = base.with_suffix(".npz")
        np.savez_compressed(p, **{c: df[c].to_numpy() for c in df.columns})
    return p


def read_frame(base: Path) -> Optional[pd.DataFrame]:
    pq, nz = base.with_suffix(".parquet"), base.with_suffix(".npz")
    if pq.exists() and has_parquet():
        return pd.read_parquet(pq)
    if nz.exists():
        with np.load(nz, allow_pickle=False) as z:
            return pd.DataFrame({k: z[k] for k in z.files})
    return None
