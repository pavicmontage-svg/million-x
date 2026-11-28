"""Historical data from data.binance.vision (spec 10).

* Perps (um): klines, markPriceKlines (stops trigger on mark price), fundingRate.
* Spot: klines (strategy B).
Monthly archives for finished months, daily archives for the running month (and as
fallback when a monthly file is not published yet). Every zip is checked against its
.CHECKSUM (sha256). Timestamps are normalised to UTC milliseconds (spot archives use
microseconds since 2025-01-01). Kline and mark-price archives share file names, so
raw files are cached under separate directories.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

import httpx
import numpy as np
import pandas as pd

from ..runtime.clock import INTERVAL_MS
from .store import dataset_path, read_frame, write_frame

log = logging.getLogger("mxbot.data")

BASE_URL = "https://data.binance.vision/data"
KLINE_COLUMNS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
                 "trades", "taker_buy_volume", "taker_buy_quote_volume", "ignore"]
FUNDING_COLUMNS = ["calc_time", "funding_interval_hours", "funding_rate"]
KINDS = ("klines", "markPriceKlines", "fundingRate")


@dataclass(frozen=True)
class Dataset:
    market: str            # "um" (USD-M futures) or "spot"
    kind: str              # klines | markPriceKlines | fundingRate
    symbol: str
    interval: Optional[str] = None

    def __post_init__(self) -> None:
        if self.market not in ("um", "spot"):
            raise ValueError("market must be 'um' or 'spot'")
        if self.kind not in KINDS or (self.market == "spot" and self.kind != "klines"):
            raise ValueError(f"unsupported dataset {self.market}/{self.kind}")
        if self.kind != "fundingRate" and self.interval not in INTERVAL_MS:
            raise ValueError(f"unsupported interval {self.interval}")

    @property
    def root(self) -> str:
        return "futures/um" if self.market == "um" else "spot"

    def _dir(self, period: str) -> str:
        d = f"{self.root}/{period}/{self.kind}/{self.symbol}"
        return d if self.kind == "fundingRate" else f"{d}/{self.interval}"

    def monthly_url(self, year: int, month: int) -> str:
        stem = (f"{self.symbol}-fundingRate-{year}-{month:02d}" if self.kind == "fundingRate"
                else f"{self.symbol}-{self.interval}-{year}-{month:02d}")
        return f"{BASE_URL}/{self._dir('monthly')}/{stem}.zip"

    def daily_url(self, day: date) -> Optional[str]:
        if self.kind == "fundingRate":
            return None    # funding is published monthly only
        return f"{BASE_URL}/{self._dir('daily')}/{self.symbol}-{self.interval}-{day.isoformat()}.zip"

    def cache_dir(self, data_dir: Path) -> Path:
        return data_dir / "raw" / self.root / self.kind / (self.interval or "") / self.symbol

    def store_base(self, data_dir: Path) -> Path:
        return dataset_path(data_dir, self.market, self.kind, self.symbol, self.interval)

    @property
    def time_col(self) -> str:
        return "calc_time" if self.kind == "fundingRate" else "open_time"


@dataclass
class DatasetReport:
    dataset: str
    rows: int = 0
    first_ms: Optional[int] = None
    last_ms: Optional[int] = None
    files_ok: int = 0
    files_missing: list[str] = field(default_factory=list)
    checksum_failures: list[str] = field(default_factory=list)
    duplicates_removed: int = 0
    gaps: list[dict[str, Any]] = field(default_factory=list)
    funding_intervals_h: dict[str, int] = field(default_factory=dict)
    funding_interval_mismatches: int = 0
    output: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        d["gap_count"] = len(self.gaps)
        d["missing_bars"] = int(sum(g["missing"] for g in self.gaps))
        d["gaps"] = self.gaps[:50]
        return d


def months_between(start: date, end: date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _to_ms(values: pd.Series) -> pd.Series:
    v = values.astype("int64")
    return v.where(v < 10**14, v // 1000)   # microseconds -> milliseconds


def parse_csv_bytes(raw: bytes, kind: str) -> pd.DataFrame:
    """Archives exist with and without a header row."""
    first = raw.split(b"\n", 1)[0].split(b",")[0].strip()
    has_header = not first.lstrip(b"-").isdigit()
    cols = FUNDING_COLUMNS if kind == "fundingRate" else KLINE_COLUMNS
    df = pd.read_csv(io.BytesIO(raw), header=0 if has_header else None)
    if has_header:
        df = df.rename(columns={"last_funding_rate": "funding_rate", "count": "trades"})
    if not has_header:
        df.columns = cols[:len(df.columns)]
    df = df[[c for c in cols if c != "ignore" and c in df.columns]].copy()
    if kind == "fundingRate":
        df["calc_time"] = _to_ms(df["calc_time"])
        df["funding_interval_hours"] = df["funding_interval_hours"].astype("int64")
        df["funding_rate"] = df["funding_rate"].astype("float64")
    else:
        for c in ("open_time", "close_time"):
            df[c] = _to_ms(df[c])
        for c in ("open", "high", "low", "close", "volume", "quote_volume", "taker_buy_volume",
                  "taker_buy_quote_volume"):
            df[c] = df[c].astype("float64")
        df["trades"] = df["trades"].astype("int64")
    return df


def find_gaps(times_ms: np.ndarray, step_ms: int) -> list[dict[str, Any]]:
    if len(times_ms) < 2:
        return []
    t = np.asarray(times_ms, dtype="int64")
    d = np.diff(t)
    idx = np.nonzero(d > step_ms)[0]
    return [{"after_ms": int(t[i]), "next_ms": int(t[i + 1]), "missing": int(d[i] // step_ms - 1)} for i in idx]


class VisionDownloader:
    def __init__(self, data_dir: str | Path, *, client: Optional[httpx.AsyncClient] = None,
                 concurrency: int = 4, verify_checksum: bool = True, today: Optional[date] = None):
        self.data_dir = Path(data_dir)
        self._client = client or httpx.AsyncClient(timeout=60, follow_redirects=True)
        self._own = client is None
        self.sem = asyncio.Semaphore(concurrency)
        self.verify = verify_checksum
        self.today = today or date.today()

    async def aclose(self) -> None:
        if self._own:
            await self._client.aclose()

    async def _get(self, url: str) -> Optional[bytes]:
        for attempt in range(4):
            try:
                async with self.sem:
                    r = await self._client.get(url)
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                return r.content
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise
                log.warning("download retry %s: %s", url.rsplit('/', 1)[-1], e)
                await asyncio.sleep(2 ** attempt)
        return None

    async def fetch_zip(self, ds: Dataset, url: str, rep: DatasetReport) -> Optional[bytes]:
        """Returns the CSV bytes inside the zip (cached + checksum-verified)."""
        cache = ds.cache_dir(self.data_dir) / url.rsplit("/", 1)[-1]
        ok_marker = cache.with_suffix(".zip.ok")
        if cache.exists() and ok_marker.exists():
            data = cache.read_bytes()
        else:
            data = await self._get(url)
            if data is None:
                return None
            if self.verify:
                chk = await self._get(url + ".CHECKSUM")
                if chk is not None:
                    expected = chk.decode().split()[0].strip().lower()
                    if hashlib.sha256(data).hexdigest() != expected:
                        rep.checksum_failures.append(url.rsplit("/", 1)[-1])
                        return None
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(data)
            ok_marker.write_text("sha256 ok" if self.verify else "unverified")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.endswith(".csv")]
            return z.read(names[0]) if names else None

    async def download(self, ds: Dataset, start: date, end: Optional[date] = None) -> DatasetReport:
        end = min(end or self.today, self.today - timedelta(days=1))
        rep = DatasetReport(dataset=f"{ds.market}/{ds.kind}/{ds.interval or '-'}/{ds.symbol}")
        current_month = (self.today.year, self.today.month)
        jobs: list[tuple[str, Any]] = []
        for (y, m) in months_between(start, end):
            if (y, m) == current_month:
                jobs.append(("daily-month", (y, m)))
            else:
                jobs.append(("monthly", (y, m)))
        frames: list[pd.DataFrame] = []

        async def run_month(y: int, m: int) -> None:
            csv = await self.fetch_zip(ds, ds.monthly_url(y, m), rep)
            if csv is not None:
                rep.files_ok += 1
                frames.append(parse_csv_bytes(csv, ds.kind))
                return
            # A missing monthly archive is either before listing / after delisting, or the
            # previous month is not published yet. Only recent months fall back to daily files.
            if (self.today - date(y, m, 1)).days <= 62:
                await run_days(y, m)
            else:
                rep.files_missing.append(ds.monthly_url(y, m).rsplit("/", 1)[-1])

        async def run_days(y: int, m: int) -> None:
            first = date(y, m, 1)
            last = min(end, (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)))
            days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
            if ds.daily_url(first) is None:
                rep.files_missing.append(ds.monthly_url(y, m).rsplit("/", 1)[-1])
                return
            got = await asyncio.gather(*(self.fetch_zip(ds, ds.daily_url(d), rep) for d in days))
            n_ok = 0
            for d, csv in zip(days, got):
                if csv is None:
                    rep.files_missing.append(ds.daily_url(d).rsplit("/", 1)[-1])
                else:
                    n_ok += 1
                    frames.append(parse_csv_bytes(csv, ds.kind))
            rep.files_ok += n_ok

        await asyncio.gather(*(run_month(*a) if kind == "monthly" else run_days(*a) for kind, a in jobs))
        rep.output = str(self.merge_and_store(ds, frames, rep))
        return rep

    def merge_and_store(self, ds: Dataset, frames: list[pd.DataFrame], rep: DatasetReport) -> Path:
        base = ds.store_base(self.data_dir)
        old = read_frame(base)
        parts = ([old] if old is not None else []) + frames
        if not parts:
            return base
        df = pd.concat(parts, ignore_index=True)
        n = len(df)
        df = df.drop_duplicates(subset=[ds.time_col], keep="last").sort_values(ds.time_col).reset_index(drop=True)
        rep.duplicates_removed = n - len(df)   # includes overlap with already stored rows
        rep.rows = len(df)
        if len(df):
            rep.first_ms, rep.last_ms = int(df[ds.time_col].iloc[0]), int(df[ds.time_col].iloc[-1])
        if ds.kind == "fundingRate":
            diffs_h = (np.diff(df["calc_time"].to_numpy()) / 3_600_000).round().astype(int)
            vals, counts = np.unique(diffs_h, return_counts=True)
            rep.funding_intervals_h = {str(int(v)): int(c) for v, c in zip(vals, counts)}
            declared = df["funding_interval_hours"].to_numpy()[1:]
            rep.funding_interval_mismatches = int(np.sum(declared != diffs_h))
        else:
            rep.gaps = find_gaps(df["open_time"].to_numpy(), INTERVAL_MS[ds.interval])
        return write_frame(df, base)


def datasets_for(symbols: Iterable[str], kinds: Iterable[str], intervals: Iterable[str],
                 market: str = "um") -> list[Dataset]:
    out = []
    for s in symbols:
        for k in kinds:
            if k == "fundingRate":
                out.append(Dataset(market, k, s))
            else:
                out.extend(Dataset(market, k, s, i) for i in intervals)
    return out


# Data the spec needs for strategies A and C (Phase 2-4). B's universe is built in Phase 5.
PRESETS: dict[str, dict[str, Any]] = {
    "a-c": {"market": "um", "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
            "kinds": ["klines", "markPriceKlines", "fundingRate"], "intervals": ["4h", "15m", "1m"],
            "start": "2020-01-01"},
}
