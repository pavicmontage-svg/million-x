"""Small helpers for markdown backtest reports and charts."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import numpy as np

from ..backtest.metrics import daily_equity

DAY_MS = 86_400_000


def fmt(x: Any, nd: int = 2) -> str:
    if x is None:
        return "–"
    if isinstance(x, float):
        if math.isinf(x):
            return "∞"
        if math.isnan(x):
            return "–"
        return f"{x:,.{nd}f}".replace(",", " ")
    return str(x)


def table(rows: Sequence[dict[str, Any]], cols: Sequence[tuple[str, str]], nd: int = 2) -> str:
    head = "| " + " | ".join(c[1] for c in cols) + " |"
    sep = "|" + "|".join("---" for _ in cols) + "|"
    body = ["| " + " | ".join(fmt(r.get(k), nd) for k, _ in cols) + " |" for r in rows]
    return "\n".join([head, sep, *body])


STAT_COLS = [("name", "Postavka"), ("trades", "Tradeova"), ("expectancy_r", "Expectancy (R)"),
             ("profit_factor", "PF"), ("win_rate_pct", "Win %"), ("max_dd_pct", "Max DD %"),
             ("cagr_pct", "CAGR %"), ("sharpe", "Sharpe"), ("fees", "Fee (USDT)"), ("funding", "Funding (USDT)")]


def equity_chart(path: Path, series: dict[str, Sequence[tuple[int, float]]], title: str) -> Optional[Path]:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from datetime import datetime, timezone
    except ImportError:
        return None
    fig, ax = plt.subplots(figsize=(10, 4.2), dpi=110)
    for name, eq in series.items():
        d, v = daily_equity(eq)
        if len(d):
            ax.plot([datetime.fromtimestamp(x / 1000, tz=timezone.utc) for x in d], v, label=name, linewidth=1.3)
    ax.set_title(title)
    ax.set_ylabel("Kapital (USDT)")
    ax.grid(alpha=0.3)
    ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)
    return path


def per_group(trades: Iterable[Any], key) -> list[dict[str, Any]]:
    groups: dict[str, list] = {}
    for t in trades:
        groups.setdefault(key(t), []).append(t)
    out = []
    for k in sorted(groups):
        tr = groups[k]
        r = np.array([t.r for t in tr])
        pnl = np.array([t.pnl_net for t in tr])
        losses = -pnl[pnl <= 0].sum()
        out.append({"name": k, "trades": len(tr), "expectancy_r": float(r.mean()),
                    "profit_factor": float(pnl[pnl > 0].sum() / losses) if losses > 0 else math.inf,
                    "win_rate_pct": float((pnl > 0).mean() * 100), "pnl": float(pnl.sum())})
    return out


def day_change(equity: Sequence[tuple[int, float]], day_ms: int) -> Optional[float]:
    d, v = daily_equity(equity)
    idx = np.nonzero(d == day_ms)[0]
    if not len(idx) or idx[0] == 0:
        return None
    return float((v[idx[0]] / v[idx[0] - 1] - 1) * 100)


def worst_days(equity: Sequence[tuple[int, float]], n: int = 5) -> list[tuple[str, float]]:
    from datetime import datetime, timezone
    d, v = daily_equity(equity)
    if len(v) < 2:
        return []
    r = np.diff(v) / v[:-1]
    idx = np.argsort(r)[:n]
    return [(datetime.fromtimestamp(d[i + 1] / 1000, tz=timezone.utc).strftime("%Y-%m-%d"), float(r[i] * 100))
            for i in idx]
