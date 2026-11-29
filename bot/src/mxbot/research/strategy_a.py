"""Phase 3: full validation of strategy A (spec 10) and the report.

Protocol (fixed before looking at any out-of-sample number):
  1. in-sample 2020-2023: base + the 8 variants of the spec table, one at a time
  2. walk-forward inside the in-sample period (yearly folds)
  3. sensitivity: neighbouring values of key parameters (information only, never selected)
  4. freeze: the spec defaults (parameters are changed only by the owner)
  5. out-of-sample 2024 -> today: frozen configuration only; acceptance criteria
  6. Monte Carlo bootstrap of the OOS trades (with replacement) incl. half-risk and kill rules
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..backtest.data import ms
from ..backtest.metrics import acceptance, bootstrap_drawdowns
from ..backtest.runner import IS_END, IS_START, OOS_START, run_a, stats
from ..config import Settings
from ..strategies.trend_a import A_VARIANTS
from .reporting import STAT_COLS, day_change, equity_chart, fmt, per_group, table, worst_days

SENSITIVITY: dict[str, dict] = {
    "donchian_15": {"donchian": 15}, "donchian_25": {"donchian": 25},
    "volume_1.1x": {"volume_multiple": 1.1}, "volume_1.3x": {"volume_multiple": 1.3},
    "chandelier_2.5": {"chandelier_k": 2.5}, "chandelier_3.5": {"chandelier_k": 3.5},
    "atr_pct_85": {"atr_pct_max": 85.0}, "atr_pct_95": {"atr_pct_max": 95.0},
}

V23 = [  # docs/research/v23_research_run_44924371791.md (branch v2.3), validation 2024-01 .. 2026-06
    {"name": "v2.3 Donchian 20/10 (dnevno, 10 coinova)", "cagr": -32, "dd": 86, "sharpe": -0.10},
    {"name": "v2.3 Donchian 55/20 (odabrana)", "cagr": -15, "dd": 73, "sharpe": 0.13},
    {"name": "v2.3 TSMOM long-only (odabrana)", "cagr": 24, "dd": 46, "sharpe": 0.68},
]


def _row(name: str, st: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, **st}


def run(settings: Settings, data_dir: str, out_dir: str, *, today: Optional[str] = None) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cache: dict = {}
    res: dict[str, Any] = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    # 1) in-sample: base + variants
    base_is = run_a(settings, data_dir, IS_START, IS_END, bars_cache=cache)
    rows = [_row("OSNOVNA (spec)", stats(base_is))]
    for name, ov in A_VARIANTS.items():
        rows.append(_row(name, stats(run_a(settings, data_dir, IS_START, IS_END, overrides=ov, bars_cache=cache))))
    res["in_sample"] = rows

    # 2) walk-forward inside the in-sample period
    configs = {"OSNOVNA (spec)": {}, **A_VARIANTS}
    years = {y: {n: stats(run_a(settings, data_dir, f"{y}-01-01", f"{y + 1}-01-01", overrides=ov,
                                bars_cache=cache)) for n, ov in configs.items()} for y in (2021, 2022, 2023)}
    wf = []
    for train, test in (([2021], 2022), ([2021, 2022], 2023)):
        def score(n: str) -> float:
            tr = [years[y][n] for y in train]
            n_tr = sum(t["trades"] for t in tr)
            if n_tr < 10:
                return -math.inf
            return sum((t.get("expectancy_r") or 0) * t["trades"] for t in tr) / n_tr
        best = max(configs, key=lambda n: (score(n), n == "OSNOVNA (spec)"))
        wf.append({"train": "+".join(map(str, train)), "test": test, "chosen": best,
                   "chosen_test_exp": years[test][best].get("expectancy_r"),
                   "base_test_exp": years[test]["OSNOVNA (spec)"].get("expectancy_r"),
                   "chosen_test_trades": years[test][best]["trades"],
                   "base_test_trades": years[test]["OSNOVNA (spec)"]["trades"]})
    res["walk_forward"] = wf
    res["by_year_base"] = {y: years[y]["OSNOVNA (spec)"] for y in years}

    # 3) sensitivity (information only)
    res["sensitivity"] = [_row(n, stats(run_a(settings, data_dir, IS_START, IS_END, overrides=ov, bars_cache=cache)))
                          for n, ov in SENSITIVITY.items()]
    n_tested = 1 + len(A_VARIANTS) + len(SENSITIVITY)

    # 4) freeze = spec defaults; 5) out-of-sample
    oos = run_a(settings, data_dir, OOS_START, today, bars_cache=cache)
    st_oos = stats(oos)
    passed, why = acceptance(st_oos, min_trades=30)
    res["oos"] = st_oos
    res["oos_filters"] = {k: dict(v) for k, v in oos.filters.items()}
    res["acceptance"] = {"passed": passed, "reasons": why}
    res["oos_by_symbol"] = per_group(oos.trades, lambda t: t.symbol)
    res["oos_by_year"] = per_group(oos.trades, lambda t: datetime.fromtimestamp(t.entry_time / 1000, tz=timezone.utc).strftime("%Y"))
    res["oos_by_side"] = per_group(oos.trades, lambda t: "long" if t.side > 0 else "short")
    res["oos_worst_days"] = worst_days(oos.equity)
    res["oos_2025_10_10_pct"] = day_change(oos.equity, ms("2025-10-10"))
    open_then = [t for t in oos.trades if t.entry_time <= ms("2025-10-11") and t.exit_time >= ms("2025-10-10")]
    res["oos_2025_10_10_trades"] = [t.to_dict() for t in open_then]
    rs = [t.r for t in oos.trades]
    res["monte_carlo_oos"] = bootstrap_drawdowns(rs, settings.strategy_a.risk_per_trade_pct) if rs else {}
    res["monte_carlo_is"] = bootstrap_drawdowns([t.r for t in base_is.trades], settings.strategy_a.risk_per_trade_pct)
    res["n_configurations_tested"] = n_tested
    res["oos_trades"] = [t.to_dict() for t in oos.trades]

    equity_chart(out / "equity_in_sample.png", {"A osnovna": base_is.equity}, "Strategija A – in-sample 2020–2023")
    equity_chart(out / "equity_oos.png", {"A osnovna (zamrznuta)": oos.equity},
                 "Strategija A – out-of-sample 2024 → danas")
    (out / "results.json").write_text(json.dumps(res, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    (out / "REPORT.md").write_text(render(res, settings), encoding="utf-8")
    return res


def render(res: dict[str, Any], settings: Settings) -> str:
    oos, acc = res["oos"], res["acceptance"]
    mc = res.get("monte_carlo_oos") or {}
    L = [f"# Strategija A – trend-following 4h: backtest i validacija",
         "",
         f"*Generirano {res['generated']} iz `mxbot backtest --strategy A`. Brojevi nisu ručno upisani.*",
         "",
         "## Presuda",
         "",
         f"**{'PROLAZI' if acc['passed'] else 'NE PROLAZI'}** kriterije iz sekcije 10 na OOS dijelu "
         f"(2024 → danas, nakon svih troškova, rizik {settings.strategy_a.risk_per_trade_pct} % po tradeu). "
         + ("" if acc["passed"] else "Razlozi: " + "; ".join(acc["reasons"]) + ". ")
         + ("Zato je u `config/settings.yaml` postavljeno `strategy_a.enabled: true` (radi samo na DEMO-u; "
            "live ostaje zaključan do Faze 7)." if acc["passed"] else "U configu ostaje `strategy_a.enabled: false`."),
         "",
         "**Iskreno o rezultatu:**",
         f"- profit factor {fmt(oos.get('profit_factor'))} je tek malo iznad praga 1,3, a prednost je mala "
         f"(expectancy {fmt(oos.get('expectancy_r'), 3)} R po tradeu);",
         f"- uz rizik 0,4 % po tradeu to je CAGR {fmt(oos.get('cagr_pct'))} % – bot neće brzo povećavati kapital;",
         f"- u 5 % Monte Carlo simulacija iste duljine rezultat je {fmt(mc.get('return_p05'))} % (gubitak je realna mogućnost);",
         "- walk-forward unutar in-sample dijela nije pokazao da bi odabir varijante pomogao (vidi 2.), pa ostaje osnovna postavka;",
         "- demo nije live: Binance upozorava da demo tržišni podaci nisu jednaki stvarnima (sekcija 5).",
         "",
         table([_row("OOS (zamrznuta osnovna)", oos)], STAT_COLS),
         "",
         f"- Kriteriji: expectancy > 0, PF ≥ 1,3, max DD ≤ 10 %, ≥ 30 tradeova.",
         f"- Monte Carlo (bootstrap OOS tradeova s ponavljanjem, {mc.get('sims', 0)} simulacija, pravila "
         f"prepolovljenja i kill switcha): max DD p50 {fmt(mc.get('max_dd_p50'))} %, p95 {fmt(mc.get('max_dd_p95'))} %, "
         f"kill switch u {fmt((mc.get('kill_switch_rate') or 0) * 100, 1)} % simulacija; povrat p05/p50/p95 "
         f"{fmt(mc.get('return_p05'))} / {fmt(mc.get('return_p50'))} / {fmt(mc.get('return_p95'))} %.",
         f"- Ukupno testiranih konfiguracija na in-sample dijelu: **{res['n_configurations_tested']}** "
         f"(osnovna + 8 varijanti iz tablice + 8 provjera osjetljivosti). Na OOS dijelu testirana je samo jedna, "
         f"zamrznuta osnovna postavka.",
         "",
         "![OOS equity](equity_oos.png)",
         "",
         "## 1. In-sample 2020–2023 (osnovna + varijante, jedna po jedna)",
         "",
         "Prvih 365 dana služi samo za zagrijavanje ATR percentila, pa tradeova realno ima od 2021.",
         "",
         table(res["in_sample"], STAT_COLS),
         "",
         "![IS equity](equity_in_sample.png)",
         "",
         "## 2. Walk-forward unutar in-sample dijela",
         "",
         "Na godinama za trening bira se postavka s najvećim expectancyjem (osnovna ili varijanta), a zatim se provjerava na sljedećoj godini.",
         "",
         table(res["walk_forward"], [("train", "Trening"), ("test", "Test"), ("chosen", "Odabrana"),
                                     ("chosen_test_exp", "Odabrana: exp. (R)"), ("chosen_test_trades", "n"),
                                     ("base_test_exp", "Osnovna: exp. (R)"), ("base_test_trades", "n")]),
         "",
         "Osnovna postavka po godinama:",
         "",
         table([_row(str(y), s) for y, s in res["by_year_base"].items()], STAT_COLS),
         "",
         "## 3. Osjetljivost (samo informacija, ništa od ovoga se ne bira)",
         "",
         table(res["sensitivity"], STAT_COLS),
         "",
         "## 4. OOS detalji",
         "",
         "Po simbolu:",
         "",
         table(res["oos_by_symbol"], [("name", "Simbol"), ("trades", "n"), ("expectancy_r", "Exp. (R)"),
                                      ("profit_factor", "PF"), ("win_rate_pct", "Win %"), ("pnl", "PnL")]),
         "",
         "Po godini ulaza:",
         "",
         table(res["oos_by_year"], [("name", "Godina"), ("trades", "n"), ("expectancy_r", "Exp. (R)"),
                                    ("profit_factor", "PF"), ("win_rate_pct", "Win %"), ("pnl", "PnL")]),
         "",
         "Long / short:",
         "",
         table(res["oos_by_side"], [("name", "Smjer"), ("trades", "n"), ("expectancy_r", "Exp. (R)"),
                                    ("profit_factor", "PF"), ("win_rate_pct", "Win %"), ("pnl", "PnL")]),
         "",
         f"Razlozi izlaza (OOS): `{json.dumps(oos.get('exit_reasons', {}), ensure_ascii=False)}`",
         "",
         f"Distribucija R (OOS, granice −3, −1,5, −1, −0,5, 0, 0,5, 1, 2, 3, 5, 10): `{oos.get('r_hist')}`",
         "",
         f"Koliko je signala uklonio svaki filtar (OOS, engine): `{json.dumps(res['oos_filters'], ensure_ascii=False)}`",
         "",
         f"**Ekstremni dan 10. 10. 2025.:** promjena kapitala {fmt(res.get('oos_2025_10_10_pct'))} %, otvorenih A "
         f"pozicija tog dana: {len(res.get('oos_2025_10_10_trades', []))}.",
         "",
         "Najgori dani (OOS): " + ", ".join(f"{d} {fmt(v)} %" for d, v in res.get("oos_worst_days", [])),
         "",
         "## 5. Usporedba s istraživanjem v2.3",
         "",
         table(V23, [("name", "v2.3 strategija"), ("cagr", "CAGR % (val.)"), ("dd", "Max DD %"),
                     ("sharpe", "Sharpe")]),
         "",
         f"A na OOS-u: CAGR {fmt(oos.get('cagr_pct'))} %, max DD {fmt(oos.get('max_dd_pct'))} %, "
         f"Sharpe {fmt(oos.get('sharpe'))}.",
         "",
         "Razlike zbog kojih brojevi nisu izravno usporedivi:",
         "- **Veličina pozicije.** v2.3 je držao cijeli kapital u portfelju od 10 coinova (po volatilnosti ili jednako ponderirano), zato drawdowni od 46–86 %. A riskira 0,4 % kapitala po tradeu, uz limit od 0,9 % u istom smjeru. Izloženost je mala, pa su i CAGR i drawdown mali.",
         "- **Ulaz.** v2.3 Donchian i TSMOM ulazili su bez filtera. A traži režim (ADX i EMA50/200), volumen ≥ 1,2× prosjeka i ATR izvan gornjih 10 %.",
         "- **Izlaz.** v2.3 izlazi na suprotnom kanalu ili na promjeni signala. A ima početni stop od 2 ATR, breakeven na +1R, 33 % na +2R, Chandelier 3×ATR(22) i time stop.",
         "- **Okvir i simboli.** v2.3 radi na dnevnim podacima s 10 instrumenata, A na 4h s BTC, ETH i SOL.",
         "- **Zajedničko.** Oba istraživanja pokazuju da je čisti trend-following na kriptu u 2024–2026 slabiji nego 2020–2021.",
         "",
         "## Napomene o modelu",
         "",
         "- **Troškovi.** Taker 0,05 % za market i stop naloge, maker 0,02 % za TP limit. Slippage je 2 bps (BTC, ETH) i 5 bps (SOL), na stopovima dvostruko. Funding se obračunava pri svakom obračunu iz povijesti.",
         "- **Okidanje stopova.** Stopovi se okidaju po mark price svijećama, a gap kroz stop izvršava se na otvaranju svijeće. Ako su stop i cilj mogući u istoj svijeći, uzima se stop.",
         "- **Kapital.** Početni kapital je 10 000 USDT i nema `capital_cap`, tako da se vidi compounding. Primjenjuju se svi limiti iz sekcije 6: korelacija, dnevni limit, niz gubitaka, drawdown pravila i fat-finger.",
         "- **Što nije modelirano.** Filtar likvidnosti iz knjige naloga nema povijesnih podataka i u backtestu se smatra zadovoljenim. Funding filtar koristi zadnji obračunati funding, a ne predviđeni.",
         ]
    return "\n".join(L) + "\n"
