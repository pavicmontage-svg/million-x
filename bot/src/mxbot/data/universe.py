"""Point-in-time symbol universe from the data.binance.vision bucket listing (strategy B).

The archive keeps symbols after delisting, so the universe on any past date can be
rebuilt without survivorship bias.
"""
from __future__ import annotations

import asyncio
import re
from typing import Optional

import httpx

LIST_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
_PREFIX = re.compile(r"<Prefix>([^<]*)</Prefix>")
_KEY = re.compile(r"<Key>([^<]*)</Key>")
_TRUNC = re.compile(r"<IsTruncated>(true|false)</IsTruncated>")
_NEXT = re.compile(r"<NextMarker>([^<]*)</NextMarker>")

# not crypto / pegged assets (B excludes stablecoins and non-crypto underlyings)
NON_CRYPTO_BASES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USD1", "EUR", "EURI", "AEUR", "PYUSD",
                    "RLUSD", "XUSD", "UST", "USTC", "GBP", "TRY", "BRL", "XAU", "XAG", "PAXG", "XAUT", "BFUSD", "USDS"}


async def _list(client: httpx.AsyncClient, prefix: str, delimiter: bool = True) -> tuple[list[str], list[str]]:
    prefixes, keys, marker = [], [], ""
    while True:
        params = {"prefix": prefix}
        if delimiter:
            params["delimiter"] = "/"
        if marker:
            params["marker"] = marker
        r = await client.get(LIST_URL, params=params)
        r.raise_for_status()
        txt = r.text
        prefixes += [p for p in _PREFIX.findall(txt) if p != prefix]
        keys += _KEY.findall(txt)
        trunc = _TRUNC.search(txt)
        if not trunc or trunc.group(1) != "true":
            return prefixes, keys
        nxt = _NEXT.search(txt)
        marker = nxt.group(1) if nxt else (keys[-1] if keys else prefixes[-1])


async def list_symbols(client: httpx.AsyncClient, path: str) -> list[str]:
    """e.g. path='data/futures/um/monthly/fundingRate/' -> ['0GUSDT', ...]."""
    pre, _ = await _list(client, path)
    return sorted(p[len(path):].strip("/") for p in pre)


async def list_months(client: httpx.AsyncClient, path: str) -> list[tuple[int, int]]:
    """Months with a monthly archive under a symbol directory."""
    _, keys = await _list(client, path, delimiter=False)
    out = set()
    for k in keys:
        m = re.search(r"-(\d{4})-(\d{2})\.zip$", k)
        if m:
            out.add((int(m.group(1)), int(m.group(2))))
    return sorted(out)


def b_candidates(perp_symbols: list[str], spot_symbols: list[str], exclude: set[str]) -> list[str]:
    """USDT perps with a same-named spot pair (equal base quantity on both legs).
    1000x-multiplier perps (1000PEPEUSDT vs PEPEUSDT) are excluded: the legs would need a
    1000:1 hedge ratio (documented limitation)."""
    spot = set(spot_symbols)
    out = []
    for s in perp_symbols:
        if not s.endswith("USDT") or s in exclude:
            continue
        base = s[:-4]
        if base in NON_CRYPTO_BASES or re.match(r"^1000+", base) or not base:
            continue
        if s in spot:
            out.append(s)
    return out


async def build_candidate_list(exclude: set[str], client: Optional[httpx.AsyncClient] = None) -> dict:
    own = client is None
    client = client or httpx.AsyncClient(timeout=60)
    try:
        perps = await list_symbols(client, "data/futures/um/monthly/fundingRate/")
        spots = await list_symbols(client, "data/spot/monthly/klines/")
        cands = b_candidates(perps, spots, exclude)
        return {"perps": perps, "spots_count": len(spots), "candidates": cands}
    finally:
        if own:
            await client.aclose()


async def months_for(symbols: list[str], path_fmt: str, concurrency: int = 16,
                     client: Optional[httpx.AsyncClient] = None) -> dict[str, list[tuple[int, int]]]:
    own = client is None
    client = client or httpx.AsyncClient(timeout=60)
    sem = asyncio.Semaphore(concurrency)

    async def one(s: str):
        async with sem:
            return s, await list_months(client, path_fmt.format(symbol=s))
    try:
        return dict(await asyncio.gather(*(one(s) for s in symbols)))
    finally:
        if own:
            await client.aclose()
