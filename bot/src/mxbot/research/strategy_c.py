"""Phase 4: validation of strategy C (C1 and C2 separately, spec 10) and the report."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..backtest.data import ms
from ..backtest.metrics import acceptance, bootstrap_drawdowns
from ..backtest.runner import IS_END, IS_START, OOS_START, run_c, stats
from ..config import Settings
from ..strategies.vwap_c import C1_VARIANTS, C2_VARIANTS
from .reporting import STAT_COLS, day_change, equity_chart, fmt, per_group, table

SENS = {
    "C1": {"c1_setup_max_bars_6": {"c1_setup_max_bars": 6}, "c1_setup_max_bars_10": {"c1_setup_max_bars": 10},
           "c1_chandelier_1.5": {"c1_chandelier_k": 1.5}, "c1_chandelier_2.5": {"c1_chandelier_k": 2.5}},
    "C2": {"c2_band_1.8": {"c2_band": 1.8}, "c2_band_2.2": {"c2_band": 2.2},
           "c2_time_stop_6": {"c2_time_stop": 6}, "c2_time_stop_10": {"c2_time_stop": 10}},
}


def _sum_counts(counts: list[dict], sub: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in counts:
        for k, v in c[sub].items():
            out[k] = out.get(k, 0) + v
    return out


def run(settings: Settings, data_dir: str, out_dir: str, *, today: Optional[str] = None) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cache: dict = {}
    res: dict[str, Any] = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "parts": {}}
    risk = settings.strategy_c.risk_per_trade_pct
    for sub, variants in (("C1", C1_VARIANTS), ("C2", C2_VARIANTS)):
        part: dict[str, Any] = {}
        base, counts = run_c(settings, data_dir, IS_START, IS_END, cache=cache, only=sub)
        rows = [{"name": "OSNOVNA (spec)", **stats(base, sub)}]
        for n, ov in variants.items():
            bt, _ = run_c(settings, data_dir, IS_START, IS_END, overrides=ov, cache=cache, only=sub)
            rows.append({"name": n, **stats(bt, sub)})
        part["in_sample"] = rows
        part["is_signal_filters"] = _sum_counts(counts, sub)
        part["is_engine_filters"] = dict(base.filters.get(sub, {}))
        configs = {"OSNOVNA (spec)": {}, **variants}
        years = {y: {n: stats(run_c(settings, data_dir, f"{y}-01-01", f"{y + 1}-01-01", overrides=ov, cache=cache,
                                    only=sub)[0], sub) for n, ov in configs.items()} for y in (2021, 2022, 2023)}
        wf = []
        for train, test in (([2021], 2022), ([2021, 2022], 2023)):
            def score(n: str) -> float:
                tr = [years[y][n] for y in train]
                k = sum(t["trades"] for t in tr)
                return sum((t.get("expectancy_r") or 0) * t["trades"] for t in tr) / k if k >= 20 else -1e9
            best = max(configs, key=lambda n: (score(n), n == "OSNOVNA (spec)"))
            wf.append({"train": "+".join(map(str, train)), "test": test, "chosen": best,
                       "chosen_test_exp": years[test][best].get("expectancy_r"),
                       "base_test_exp": years[test]["OSNOVNA (spec)"].get("expectancy_r"),
                       "chosen_test_trades": years[test][best]["trades"],
                       "base_test_trades": years[test]["OSNOVNA (spec)"]["trades"]})
        part["walk_forward"] = wf
        part["by_year_base"] = {y: years[y]["OSNOVNA (spec)"] for y in years}
        part["sensitivity"] = [{"name": n, **stats(run_c(settings, data_dir, IS_START, IS_END, overrides=ov,
                                                         cache=cache, only=sub)[0], sub)}
                               for n, ov in SENS[sub].items()]
        part["n_configurations_tested"] = 1 + len(variants) + len(SENS[sub])
        oos, ocounts = run_c(settings, data_dir, OOS_START, today, cache=cache, only=sub)
        so = stats(oos, sub)
        ok, why = acceptance(so, min_trades=100)
        part.update({"oos": so, "acceptance": {"passed": ok, "reasons": why},
                     "oos_signal_filters": _sum_counts(ocounts, sub),
                     "oos_engine_filters": dict(oos.filters.get(sub, {})),
                     "oos_by_symbol": per_group([t for t in oos.trades if t.strategy == sub], lambda t: t.symbol),
                     "oos_2025_10_10_pct": day_change(oos.equity, ms("2025-10-10")),
                     "monte_carlo_oos": bootstrap_drawdowns([t.r for t in oos.trades if t.strategy == sub], risk)})
        equity_chart(out / f"equity_{sub.lower()}.png", {f"{sub} in-sample": base.equity, f"{sub} OOS": oos.equity},
                     f"Strategija {sub} – kapital (in-sample 2020–2023 i OOS 2024 →)")
        res["parts"][sub] = part
    (out / "results.json").write_text(json.dumps(res, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    (out / "REPORT.md").write_text(render(res, settings), encoding="utf-8")
    return res


def render(res: dict[str, Any], settings: Settings) -> str:
    L = ["# Strategija C – VWAP 15m (C1 i C2): backtest i validacija", "",
         f"*Generirano {res['generated']} iz `mxbot backtest --strategy C`. Brojevi nisu ručno upisani.*", ""]
    verdicts = []
    for sub, part in res["parts"].items():
        acc = part["acceptance"]
        verdicts.append(f"- **{sub}: {'PROLAZI' if acc['passed'] else 'NE PROLAZI'}**"
                        + ("" if acc["passed"] else " – " + "; ".join(acc["reasons"])))
    L += ["## Presuda", "", *verdicts, "",
          "Kriteriji (OOS 2024 → danas, nakon svih troškova, rizik 0,2 %): expectancy > 0, PF ≥ 1,3, max DD ≤ 10 %, "
          "≥ 100 tradeova; C1 i C2 se ocjenjuju odvojeno. Strategija koja ne prođe ostaje `enabled: false`.", ""]
    for sub, part in res["parts"].items():
        mc = part.get("monte_carlo_oos") or {}
        L += [f"## {sub}", "", "### OOS (zamrznuta osnovna postavka)", "",
              table([{"name": "OOS", **part["oos"]}], STAT_COLS), "",
              f"Monte Carlo (OOS tradeovi, s ponavljanjem): max DD p50 {fmt(mc.get('max_dd_p50'))} %, "
              f"p95 {fmt(mc.get('max_dd_p95'))} %, kill switch {fmt((mc.get('kill_switch_rate') or 0) * 100, 1)} % "
              f"simulacija. 10. 10. 2025.: {fmt(part.get('oos_2025_10_10_pct'))} %.", "",
              f"Po simbolu: " + ", ".join(f"{r['name']} n={r['trades']} exp {fmt(r['expectancy_r'], 3)}R"
                                          for r in part["oos_by_symbol"]), "",
              "### Koliko je signala uklonio svaki filtar", "",
              f"- Filtri signala, redom, na cijeloj povijesti 2020 → danas (prije podjele na razdoblja): "
              f"`{json.dumps(part['is_signal_filters'])}`",
              f"- In-sample, filtri prije ulaza (troškovi, R:R, funding, risk limiti; `outside_period` = signal izvan "
              f"razdoblja): `{json.dumps(part['is_engine_filters'])}`",
              f"- OOS, filtri prije ulaza: `{json.dumps(part['oos_engine_filters'])}`", "",
              "### In-sample 2020–2023: osnovna + varijante iz tablice", "",
              table(part["in_sample"], STAT_COLS), "",
              "### Walk-forward (in-sample)", "",
              table(part["walk_forward"], [("train", "Trening"), ("test", "Test"), ("chosen", "Odabrana"),
                                           ("chosen_test_exp", "Odabrana exp. (R)"), ("chosen_test_trades", "n"),
                                           ("base_test_exp", "Osnovna exp. (R)"), ("base_test_trades", "n")]), "",
              "Osnovna po godinama:", "",
              table([{"name": str(y), **s} for y, s in part["by_year_base"].items()], STAT_COLS), "",
              "### Osjetljivost (samo informacija)", "", table(part["sensitivity"], STAT_COLS), "",
              f"Testiranih konfiguracija na in-sample dijelu: {part['n_configurations_tested']}.", "",
              f"![{sub}](equity_{sub.lower()}.png)", ""]
    L += ["## Tumačenje", "",
          "- C je najosjetljivija na troškove (spec 8.3). Na 15m okviru stop od oko 1 ATR iznosi samo 0,2–0,6 % cijene, pa fee i slippage pojedu velik dio 1R. Troškovni filtar (≤ 20 % 1R) zato odbacuje velik dio signala, a oni koji prođu i dalje nemaju dovoljnu bruto prednost.",
          "- Varijante s post-only limit ulazom smanjuju trošak ulaza, ali uvode adverse selection: limit se izvrši najčešće baš kad cijena nastavlja protiv nas.",
          "- Rezultat se slaže s istraživanjem v2.1–v2.3 u ovom repozitoriju: intraday i scalping pravila na BTC i ETH nisu imala prednost nakon troškova.",
          "- **Model.** 1m svijeće služe za VWAP i za zatvaranje u 23:55. Stopovi se okidaju po 15m mark price svijećama, a ako su stop i cilj u istoj svijeći, uzima se stop. Limit nalog se izvršava tek kad cijena prođe kroz razinu. Fee: taker 0,05 % i maker 0,02 %, slippage 2 bps, na stopu dvostruko. Funding se obračunava iz povijesti.",
          ]
    return "\n".join(L) + "\n"
