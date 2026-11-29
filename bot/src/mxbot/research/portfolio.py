"""Portfolio check (spec 10): the enabled strategies together, with all risk limits, and
the Monte Carlo 95th percentile of the max drawdown (half-risk and kill rules applied)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ..backtest.metrics import daily_equity, max_drawdown, portfolio_bootstrap
from ..backtest.runner import IS_START, OOS_START, run_portfolio, stats
from ..config import Settings
from .reporting import STAT_COLS, equity_chart, fmt, table


def _daily_block_bootstrap(daily_ret: np.ndarray, sims: int = 5000, block: int = 10, seed: int = 5,
                           half_at: float = 10, recover_at: float = 5, kill_at: float = 15) -> dict[str, float]:
    rng = np.random.default_rng(seed)
    n = len(daily_ret)
    if n < block * 2:
        return {}
    dds, kills = np.empty(sims), 0
    for s in range(sims):
        seq = np.concatenate([daily_ret[i:i + block] for i in rng.integers(0, n - block, n // block + 1)])[:n]
        eq, peak, mdd, half = 1.0, 1.0, 0.0, False
        for r in seq:
            eq *= 1 + r * (0.5 if half else 1.0)
            peak = max(peak, eq)
            dd = (1 - eq / peak) * 100
            mdd = max(mdd, dd)
            if dd >= kill_at:
                kills += 1
                break
            half = dd >= half_at or (half and dd >= recover_at)
        dds[s] = mdd
    return {"max_dd_p50": float(np.percentile(dds, 50)), "max_dd_p95": float(np.percentile(dds, 95)),
            "kill_switch_rate": kills / sims}


def run(settings: Settings, data_dir: str, out_dir: str) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    enabled = [n for n, on in (("A", settings.strategy_a.enabled), ("B", settings.strategy_b.enabled),
                               ("C", settings.strategy_c.enabled)) if on]
    res: dict[str, Any] = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "enabled": enabled}
    if "A" not in enabled and "C" not in enabled:
        res["note"] = "nijedna A/C strategija nije uključena"
    oos = run_portfolio(settings, data_dir, OOS_START, None, include_c="C" in enabled)
    full = run_portfolio(settings, data_dir, IS_START, None, include_c="C" in enabled)
    res["oos"] = stats(oos)
    res["full"] = stats(full)
    rs = {"A": ([t.r for t in full.trades if t.strategy == "A"], settings.strategy_a.risk_per_trade_pct)}
    if "C" in enabled:
        rs["C"] = ([t.r for t in full.trades if t.strategy.startswith("C")], settings.strategy_c.risk_per_trade_pct)
    res["mc_trades"] = portfolio_bootstrap(rs)
    d, v = daily_equity([e for e in full.equity if e[0] >= full.cfg.start_ms])
    res["mc_daily_blocks"] = _daily_block_bootstrap(np.diff(v) / v[:-1]) if len(v) > 30 else {}
    res["mc_p95_dd"] = max(res["mc_trades"].get("max_dd_p95", 0), res["mc_daily_blocks"].get("max_dd_p95", 0))
    res["passed"] = res["mc_p95_dd"] < 15
    res["governor_events_full"] = {}
    for e in full.gov.events:
        res["governor_events_full"][e.kind] = res["governor_events_full"].get(e.kind, 0) + 1
    equity_chart(out / "equity_portfolio.png", {"portfelj 2020 →": full.equity}, "Portfelj uključenih strategija")
    (out / "results.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    (out / "REPORT.md").write_text("\n".join([
        "# Portfelj – svi limiti zajedno i Monte Carlo", "",
        f"*Generirano {res['generated']}.* Uključene strategije: **{', '.join(enabled) or 'nijedna'}**.", "",
        f"**Kriterij (sekcija 10): 95. percentil max drawdowna iz Monte Carla < 15 % → "
        f"{'PROLAZI' if res['passed'] else 'NE PROLAZI'}** (p95 = {fmt(res['mc_p95_dd'])} %).", "",
        table([{"name": "OOS 2024 →", **res["oos"]}, {"name": "Cijelo razdoblje 2020 →", **res["full"]}], STAT_COLS), "",
        f"- Monte Carlo A: bootstrap tradeova s ponavljanjem (5000 simulacija), uz pravila prepolovljenja i kill switcha. "
        f"Max DD p50 {fmt(res['mc_trades'].get('max_dd_p50'))} %, p95 {fmt(res['mc_trades'].get('max_dd_p95'))} %, "
        f"kill switch u {fmt((res['mc_trades'].get('kill_switch_rate') or 0) * 100, 1)} % simulacija.",
        f"- Monte Carlo B: blok-bootstrap dnevnih povrata cijelog portfelja (blokovi od 10 dana). "
        f"Max DD p50 {fmt(res['mc_daily_blocks'].get('max_dd_p50'))} %, p95 {fmt(res['mc_daily_blocks'].get('max_dd_p95'))} %.",
        f"- Događaji governora (cijelo razdoblje): `{json.dumps(res['governor_events_full'])}`.", "",
        "Strategija B se izvršava zasebno od A i C (delta-neutralna, ne ulazi u limit korelacije) i ima vlastiti izvještaj.", "",
        "![portfelj](equity_portfolio.png)", ""]), encoding="utf-8")
    return res
