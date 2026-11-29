"""Performance metrics (spec 10) and Monte Carlo bootstrap."""
from __future__ import annotations

import math
from typing import Any, Iterable, Optional, Sequence

import numpy as np

DAY_MS = 86_400_000


def daily_equity(equity: Sequence[tuple[int, float]]) -> tuple[np.ndarray, np.ndarray]:
    """Last equity value of each UTC day."""
    if not equity:
        return np.array([], dtype="int64"), np.array([])
    t = np.array([e[0] for e in equity], dtype="int64")
    v = np.array([e[1] for e in equity], dtype="float64")
    d = t // DAY_MS
    last = np.nonzero(np.concatenate([d[1:] != d[:-1], [True]]))[0]
    return d[last] * DAY_MS, v[last]


def max_drawdown(values: np.ndarray, times: Optional[np.ndarray] = None) -> tuple[float, float]:
    """(max drawdown fraction, longest time under water in days)."""
    if len(values) == 0:
        return 0.0, 0.0
    peak = np.maximum.accumulate(values)
    dd = 1 - values / peak
    longest = 0.0
    if times is not None and len(times):
        start = None
        for i in range(len(values)):
            if dd[i] > 0 and start is None:
                start = times[i]
            elif dd[i] == 0 and start is not None:
                longest = max(longest, (times[i] - start) / DAY_MS)
                start = None
        if start is not None:
            longest = max(longest, (times[-1] - start) / DAY_MS)
    return float(dd.max()), float(longest)


def summarize(trades: list[Any], equity: Sequence[tuple[int, float]], initial: float,
              *, strategy: Optional[str] = None) -> dict[str, Any]:
    tr = [t for t in trades if strategy is None or t.strategy == strategy]
    days, eq = daily_equity(equity)
    out: dict[str, Any] = {"trades": len(tr)}
    if len(eq) >= 2:
        rets = np.diff(eq) / eq[:-1]
        years = (days[-1] - days[0]) / DAY_MS / 365.0
        out["net_pnl"] = float(eq[-1] - initial)
        out["return_pct"] = float((eq[-1] / initial - 1) * 100)
        out["cagr_pct"] = float(((eq[-1] / initial) ** (1 / years) - 1) * 100) if years > 0 and eq[-1] > 0 else None
        mdd, dur = max_drawdown(eq, days)
        out["max_dd_pct"] = mdd * 100
        out["max_dd_days"] = dur
        sd = rets.std(ddof=1) if len(rets) > 1 else 0
        out["sharpe"] = float(rets.mean() / sd * math.sqrt(365)) if sd > 0 else None
        neg = rets[rets < 0]
        dsd = math.sqrt(float((neg ** 2).sum() / len(rets))) if len(rets) else 0
        out["sortino"] = float(rets.mean() / dsd * math.sqrt(365)) if dsd > 0 else None
        out["worst_day_pct"] = float(rets.min() * 100)
        months = (days // DAY_MS // 30)
        mon_ret = []
        for m in np.unique(months):
            idx = np.nonzero(months == m)[0]
            start_v = eq[idx[0] - 1] if idx[0] > 0 else initial
            mon_ret.append(eq[idx[-1]] / start_v - 1)
        out["worst_month_pct"] = float(min(mon_ret) * 100) if mon_ret else None
    if tr:
        r = np.array([t.r for t in tr])
        pnl = np.array([t.pnl_net for t in tr])
        wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
        out.update({
            "win_rate_pct": float((pnl > 0).mean() * 100),
            "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else (math.inf if len(wins) else None),
            "expectancy_r": float(r.mean()),
            "avg_win_r": float(r[r > 0].mean()) if (r > 0).any() else 0.0,
            "avg_loss_r": float(r[r <= 0].mean()) if (r <= 0).any() else 0.0,
            "median_r": float(np.median(r)),
            "best_r": float(r.max()), "worst_r": float(r.min()),
            "fees": float(sum(t.fees for t in tr)),
            "funding": float(sum(t.funding for t in tr)),
            "trades_pnl_net": float(pnl.sum()),
            "avg_bars": float(np.mean([t.bars for t in tr])),
            "r_hist": np.histogram(np.clip(r, -3, 10), bins=[-3, -1.5, -1, -0.5, 0, 0.5, 1, 2, 3, 5, 10])[0].tolist(),
            "exit_reasons": _counts(t.reason for t in tr),
        })
    return out


def _counts(items: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in items:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def bootstrap_drawdowns(r_values: Sequence[float], risk_pct: float, n_trades: Optional[int] = None,
                        sims: int = 5000, seed: int = 7, *, half_at: float = 10.0, recover_at: float = 5.0,
                        kill_at: float = 15.0) -> dict[str, Any]:
    """Bootstrap trades WITH replacement (spec 10) and replay them with compounding risk,
    the half-risk rule and the kill switch. Returns percentiles of max drawdown and return."""
    r = np.asarray(list(r_values), dtype="float64")
    if len(r) == 0:
        return {}
    n = n_trades or len(r)
    rng = np.random.default_rng(seed)
    dds, finals, kills = np.empty(sims), np.empty(sims), 0
    for s in range(sims):
        seq = r[rng.integers(0, len(r), n)]
        eq, peak, mdd, half = 1.0, 1.0, 0.0, False
        for x in seq:
            eq *= 1 + x * risk_pct / 100 * (0.5 if half else 1.0)
            peak = max(peak, eq)
            dd = (1 - eq / peak) * 100
            mdd = max(mdd, dd)
            if dd >= kill_at:
                kills += 1
                break
            if not half and dd >= half_at:
                half = True
            elif half and dd < recover_at:
                half = False
        dds[s], finals[s] = mdd, (eq - 1) * 100
    return {"sims": sims, "trades_per_sim": n, "max_dd_p50": float(np.percentile(dds, 50)),
            "max_dd_p95": float(np.percentile(dds, 95)), "max_dd_p99": float(np.percentile(dds, 99)),
            "return_p05": float(np.percentile(finals, 5)), "return_p50": float(np.percentile(finals, 50)),
            "return_p95": float(np.percentile(finals, 95)), "kill_switch_rate": kills / sims}


def portfolio_bootstrap(trades_by_strategy: dict[str, tuple[Sequence[float], float]], sims: int = 5000,
                        seed: int = 11, **kw) -> dict[str, Any]:
    """Pooled bootstrap: each strategy's R values with its own risk %, mixed in proportion
    to their trade counts (spec 10: portfolio simulation with halving and kill switch)."""
    pool_r, pool_risk = [], []
    for _, (rs, risk) in trades_by_strategy.items():
        pool_r += list(rs)
        pool_risk += [risk] * len(rs)
    if not pool_r:
        return {}
    r, rk = np.array(pool_r), np.array(pool_risk)
    rng = np.random.default_rng(seed)
    n = len(r)
    dds = np.empty(sims)
    kills = 0
    for s in range(sims):
        idx = rng.integers(0, n, n)
        eq, peak, mdd, half = 1.0, 1.0, 0.0, False
        for x, k in zip(r[idx], rk[idx]):
            eq *= 1 + x * k / 100 * (0.5 if half else 1.0)
            peak = max(peak, eq)
            dd = (1 - eq / peak) * 100
            mdd = max(mdd, dd)
            if dd >= kw.get("kill_at", 15.0):
                kills += 1
                break
            if not half and dd >= kw.get("half_at", 10.0):
                half = True
            elif half and dd < kw.get("recover_at", 5.0):
                half = False
        dds[s] = mdd
    return {"sims": sims, "max_dd_p50": float(np.percentile(dds, 50)), "max_dd_p95": float(np.percentile(dds, 95)),
            "kill_switch_rate": kills / sims}


def acceptance(stats: dict[str, Any], *, min_trades: int, min_pf: float = 1.3, max_dd: float = 10.0
               ) -> tuple[bool, list[str]]:
    """Spec 10 inclusion criteria (A, C1, C2). Returns (passed, reasons for failure)."""
    why = []
    if stats.get("trades", 0) < min_trades:
        why.append(f"premalo tradeova ({stats.get('trades', 0)} < {min_trades})")
    if not (stats.get("expectancy_r") or 0) > 0:
        why.append(f"expectancy {stats.get('expectancy_r', 0):.3f}R nije > 0")
    pf = stats.get("profit_factor")
    if pf is None or pf < min_pf:
        why.append(f"profit factor {pf:.2f} < {min_pf}" if pf is not None else f"profit factor - < {min_pf}")
    if (stats.get("max_dd_pct") or 0) > max_dd:
        why.append(f"max drawdown {stats.get('max_dd_pct', 0):.1f}% > {max_dd}%")
    return (not why), why
