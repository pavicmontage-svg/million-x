"""A vs B vs C: one comparison page built from the strategies' results.json files."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .reporting import fmt, table


def _load(p: Path) -> dict[str, Any]:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def build(reports_dir: str) -> dict[str, Any]:
    root = Path(reports_dir)
    a, b, c = (_load(root / n / "results.json") for n in ("strategy_a", "strategy_b", "strategy_c"))
    rows: list[dict[str, Any]] = []
    if a:
        o = a["oos"]
        rows.append({"name": "A – trend 4h", "passed": a["acceptance"]["passed"], "trades": o.get("trades"),
                     "exp": o.get("expectancy_r"), "pf": o.get("profit_factor"), "dd": o.get("max_dd_pct"),
                     "ret_year": o.get("cagr_pct"), "capital_basis": "cijeli kapital (rizik 0,4 %/trade)",
                     "why": "; ".join(a["acceptance"]["reasons"])})
    for sub in ("C1", "C2"):
        part = (c.get("parts") or {}).get(sub)
        if part:
            o = part["oos"]
            rows.append({"name": f"{sub} – VWAP 15m", "passed": part["acceptance"]["passed"], "trades": o.get("trades"),
                         "exp": o.get("expectancy_r"), "pf": o.get("profit_factor"), "dd": o.get("max_dd_pct"),
                         "ret_year": o.get("cagr_pct"), "capital_basis": "cijeli kapital (rizik 0,2 %/trade)",
                         "why": "; ".join(part["acceptance"]["reasons"])})
    if b:
        o = b["oos"]
        rows.append({"name": "B – funding/basis", "passed": b["acceptance"]["passed"], "trades": o.get("trades"),
                     "exp": None, "pf": None, "dd": o.get("max_dd_pct_of_b_capital"),
                     "ret_year": o.get("annual_return_on_b_capital_pct"),
                     "capital_basis": "kapital za B (30 % ukupnog)", "why": "; ".join(b["acceptance"]["reasons"])})
    passed = [r for r in rows if r["passed"]]
    # ranking: passed strategies first, then by risk-adjusted yearly return (return / max DD)
    def score(r: dict[str, Any]) -> float:
        ret, dd = r.get("ret_year") or 0.0, max(r.get("dd") or 0.0, 0.5)
        return (1 if r["passed"] else 0) * 1000 + ret / dd
    ranked = sorted(rows, key=score, reverse=True)
    best = ranked[0]["name"] if ranked and ranked[0]["passed"] else None
    res = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "rows": ranked, "best": best,
           "passed": [r["name"] for r in passed]}
    L = ["# Usporedba strategija A, B i C", "",
         f"*Generirano {res['generated']} iz izvještaja pojedinih strategija. Svi brojevi su OOS (2024 → danas), "
         "nakon svih troškova, sa zadanim rizikom iz specifikacije.*", "",
         f"**Najuspješnija: {best or 'nijedna ne prolazi kriterije'}.** "
         f"Prolaze kriterije iz sekcije 10: {', '.join(res['passed']) or 'nijedna'}.", "",
         table([{**r, "passed": "DA" if r["passed"] else "ne"} for r in ranked],
               [("name", "Strategija"), ("passed", "Prolazi"), ("trades", "Tradeova"), ("exp", "Expectancy (R)"),
                ("pf", "PF"), ("dd", "Max DD %"), ("ret_year", "Godišnje %"), ("capital_basis", "Postotak od"),
                ("why", "Zašto ne prolazi")]), "",
         "## Kako čitati", "",
         "- Rang je sljedeći: prvo strategije koje prolaze kriterije, zatim one s boljim omjerom godišnjeg povrata i max drawdowna.",
         "- A i C mjere rezultat u R (1R = početni rizik tradea) na cijelom kapitalu bota. B nema stop u istom smislu (delta-neutralna je), pa je prikazana kao povrat i drawdown kapitala namijenjenog B (30 %). Na ukupni kapital B donosi oko 3,3 puta manje.",
         "- Godišnji povrati su mali, jer je rizik namjerno mali: A riskira 0,4 % po tradeu, uz limit od 0,9 % u istom smjeru.",
         "- Pojedinosti, varijante, walk-forward, Monte Carlo i ekstremni dani su u izvještajima: "
         "[A](strategy_a/REPORT.md), [B](strategy_b/REPORT.md), [C](strategy_c/REPORT.md), [portfelj](portfolio/REPORT.md).", ""]
    (root / "COMPARISON.md").write_text("\n".join(L), encoding="utf-8")
    (root / "comparison.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res
