"""Indikatori na običnim Python listama (bez numpy/pandas).

Svaka funkcija vraća listu iste duljine kao ulaz; gdje vrijednost još ne
postoji (zagrijavanje) stoji None.
"""
from __future__ import annotations

import math
from collections import deque


def sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if n <= 0:
        return out
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < n or n <= 0:
        return out
    k = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    out[n - 1] = e
    for i in range(n, len(values)):
        e = values[i] * k + e * (1 - k)
        out[i] = e
    return out


def true_range(h: list[float], l: list[float], c: list[float]) -> list[float]:
    tr = []
    for i in range(len(c)):
        if i == 0:
            tr.append(h[0] - l[0])
        else:
            pc = c[i - 1]
            tr.append(max(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc)))
    return tr


def atr(h: list[float], l: list[float], c: list[float], n: int) -> list[float | None]:
    """Wilderov ATR."""
    out: list[float | None] = [None] * len(c)
    tr = true_range(h, l, c)
    if len(tr) < n or n <= 0:
        return out
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(tr)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def rolling_max_prev(values: list[float], n: int) -> list[float | None]:
    """Najveća vrijednost u prethodnih n svijeća (trenutna NIJE uključena)."""
    out: list[float | None] = [None] * len(values)
    dq: deque[int] = deque()
    for i in range(len(values)):
        if i >= n:
            out[i] = values[dq[0]]
        # dodaj i u prozor za sljedeće indekse
        while dq and values[dq[-1]] <= values[i]:
            dq.pop()
        dq.append(i)
        while dq and dq[0] <= i - n:
            dq.popleft()
    return out


def rolling_min_prev(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    dq: deque[int] = deque()
    for i in range(len(values)):
        if i >= n:
            out[i] = values[dq[0]]
        while dq and values[dq[-1]] >= values[i]:
            dq.pop()
        dq.append(i)
        while dq and dq[0] <= i - n:
            dq.popleft()
    return out


def momentum_z(c: list[float], atr_vals: list[float | None], n: int) -> list[float | None]:
    """Pomak cijene u n svijeća izražen u 'sigmama': (C - C[n]) / (ATR * sqrt(n))."""
    out: list[float | None] = [None] * len(c)
    root = math.sqrt(n)
    for i in range(n, len(c)):
        a = atr_vals[i]
        if a and a > 0:
            out[i] = (c[i] - c[i - n]) / (a * root)
    return out


def stretch(c: list[float], ema_vals: list[float | None], atr_vals: list[float | None]) -> list[float | None]:
    """Koliko je cijena 'rastegnuta' od EMA, u ATR-ovima."""
    out: list[float | None] = [None] * len(c)
    for i in range(len(c)):
        e, a = ema_vals[i], atr_vals[i]
        if e is not None and a and a > 0:
            out[i] = (c[i] - e) / a
    return out


def volume_ratio(v: list[float], n: int) -> list[float | None]:
    """Volumen svijeće / prosjek prethodnih n svijeća."""
    out: list[float | None] = [None] * len(v)
    s = 0.0
    for i in range(len(v)):
        if i >= n:
            avg = s / n
            out[i] = v[i] / avg if avg > 0 else None
            s -= v[i - n]
        s += v[i]
    return out
