"""Phase 5: strategy B backtest on a point-in-time universe and the report."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..backtest.data import ms
from ..backtest.metrics import daily_equity, max_drawdown
from ..config import Settings
from ..data.store import dataset_path, read_frame
from ..data.vision import Dataset, VisionDownloader
from ..strategies.funding_b import DAY, HOUR, BParams, SymbolData, expected_funding, funding_stats, simulate
from .reporting import equity_chart, fmt, table

DATA_END = "2026-11-01"           # funding archives are monthly: last full month is October 2026
IS = ("2020-01-01", "2024-01-01")
OOS = ("2024-01-01", DATA_END)
SENS = {"entry_avg72_20": {"entry_avg72_apr": 20.0}, "entry_avg72_30": {"entry_avg72_apr": 30.0},
        "decay_0.4": {"decay": 0.4}, "decay_0.6": {"decay": 0.6}}


def _frame(data_dir: str, market: str, kind: str, sym: str, interval: Optional[str]):
    return read_frame(dataset_path(data_dir, market, kind, sym, interval))


def load_daily(data_dir: str, symbols: list[str]) -> dict[str, SymbolData]:
    out: dict[str, SymbolData] = {}
    for s in symbols:
        pd_, sd, fd = (_frame(data_dir, "um", "klines", s, "1d"), _frame(data_dir, "spot", "klines", s, "1d"),
                       _frame(data_dir, "um", "fundingRate", s, None))
        if pd_ is None or sd is None or fd is None or pd_.empty or sd.empty or fd.empty:
            continue
        ft = (fd["calc_time"].to_numpy(dtype="int64") // 60_000) * 60_000
        out[s] = SymbolData(s, ft, fd["funding_rate"].to_numpy(dtype=float), pd_["open_time"].to_numpy(dtype="int64"),
                            pd_["quote_volume"].to_numpy(dtype=float), sd["open_time"].to_numpy(dtype="int64"),
                            sd["quote_volume"].to_numpy(dtype=float), int(pd_["open_time"].iloc[0]),
                            int(pd_["open_time"].iloc[-1]) + DAY,
                            spot_last_ms=int(sd["open_time"].iloc[-1]) + DAY)
    return out


def candidate_months(data: dict[str, SymbolData], p: BParams, start_ms: int, end_ms: int) -> dict[str, set]:
    """Months in which an entry could pass the funding tests (plus the next two for holding)."""
    need: dict[str, set] = {}
    for s, d in data.items():
        for t in d.funding_t:
            if not (start_ms <= t <= end_ms) or (t - d.first_ms) / DAY < p.min_listing_days:
                continue
            di = int(np.searchsorted(d.day, (t // DAY) * DAY)) - 1
            if di < 0 or d.perp_qv[di] < p.min_perp_qv:
                continue
            fs = funding_stats(d.funding_t, d.funding_r, int(t))
            if fs is None or fs.avg72_apr < p.entry_avg72_apr or fs.last_apr < p.entry_last_apr:
                continue
            if expected_funding(fs.avg72_apr, p) < p.cost_cover * p.round_trip_costs * 0.7:   # margin for sens.
                continue
            dt = datetime.fromtimestamp(t / 1000, tz=timezone.utc)
            y, m = dt.year, dt.month
            for k in range(3):
                need.setdefault(s, set()).add((y + (m - 1 + k) // 12, (m - 1 + k) % 12 + 1))
    return need


async def fetch_hourly(data_dir: str, need: dict[str, set]) -> dict[str, Any]:
    dl = VisionDownloader(data_dir, concurrency=12)
    sem = asyncio.Semaphore(6)
    summary: dict[str, Any] = {}

    async def one(sym: str, months: set):
        async with sem:
            reps = []
            for (y, m) in sorted(months):
                st, en = date(y, m, 1), date(y + (m == 12), m % 12 + 1, 1)
                if st >= date.fromisoformat(DATA_END):
                    continue
                for ds in (Dataset("um", "klines", sym, "1h"), Dataset("um", "markPriceKlines", sym, "1h"),
                           Dataset("spot", "klines", sym, "1h")):
                    reps.append((await dl.download(ds, st, min(en, date.fromisoformat(DATA_END)))).rows)
            summary[sym] = sum(reps)
    try:
        await asyncio.gather(*(one(s, m) for s, m in need.items()))
    finally:
        await dl.aclose()
    return summary


def attach_hourly(data_dir: str, data: dict[str, SymbolData]) -> None:
    for s, d in data.items():
        ph, mh, sh = (_frame(data_dir, "um", "klines", s, "1h"), _frame(data_dir, "um", "markPriceKlines", s, "1h"),
                      _frame(data_dir, "spot", "klines", s, "1h"))
        if ph is None or sh is None:
            continue
        ph = ph.sort_values("open_time")
        if mh is not None and not mh.empty:
            ph = ph.merge(mh[["open_time", "high"]].rename(columns={"high": "mark_high"}), on="open_time", how="left")
        else:
            ph["mark_high"] = np.nan
        ph["mark_high"] = ph["mark_high"].fillna(ph["high"])
        sh = sh.sort_values("open_time")
        d.h_t, d.h_po, d.h_pc = (ph["open_time"].to_numpy(dtype="int64"), ph["open"].to_numpy(dtype=float),
                                 ph["close"].to_numpy(dtype=float))
        d.h_mh = ph["mark_high"].to_numpy(dtype=float)
        d.s_t, d.s_o, d.s_c = (sh["open_time"].to_numpy(dtype="int64"), sh["open"].to_numpy(dtype=float),
                               sh["close"].to_numpy(dtype=float))


def summarize_b(res, capital: float, p: BParams, start: str, end: str) -> dict[str, Any]:
    tr = res.trades
    b_capital = capital * p.total_pct / 100
    eq = [(t, b_capital + v) for t, v in res.equity]
    d, v = daily_equity(eq)
    mdd, dur = max_drawdown(v, d) if len(v) else (0.0, 0.0)
    years = max((ms(end) - ms(start)) / DAY / 365, 1e-9)
    net = sum(t.pnl_net for t in tr)
    return {"trades": len(tr), "net_pnl": net, "return_on_b_capital_pct": net / b_capital * 100,
            "return_on_total_capital_pct": net / capital * 100,
            "annual_return_on_b_capital_pct": net / b_capital * 100 / years,
            "max_dd_pct_of_b_capital": mdd * 100, "max_dd_days": dur,
            "funding": sum(t.funding for t in tr), "basis_pnl": sum(t.basis_pnl for t in tr),
            "fees": sum(t.fees for t in tr), "win_rate_pct": (np.mean([t.pnl_net > 0 for t in tr]) * 100) if tr else None,
            "avg_hours": float(np.mean([t.hours for t in tr])) if tr else None,
            "exit_reasons": _counts(t.reason for t in tr), "filters": dict(res.filters),
            "checks": res.checks}


def _counts(it) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return out


def run(settings: Settings, data_dir: str, out_dir: str, *, fetch: bool = True) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    lp = Path(data_dir) / "b_universe_listing.json"
    if not lp.exists():
        # first run: build the point-in-time candidate list from the archive bucket listing
        # (then download daily data with `python scripts/download_b_daily.py`)
        from ..data.universe import build_candidate_list, months_for
        exclude = set(settings.strategy_a.symbols) | set(settings.strategy_c.symbols)
        r = asyncio.run(build_candidate_list(exclude))
        m = asyncio.run(months_for(r["candidates"], "data/futures/um/monthly/klines/{symbol}/1d/"))
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps({"candidates": r["candidates"], "perp_1d_months": m}))
    listing = json.loads(lp.read_text())
    p = BParams.from_settings(settings)
    data = load_daily(data_dir, listing["candidates"])
    need = candidate_months(data, p, ms(IS[0]), ms(OOS[1]))
    if fetch:
        asyncio.run(fetch_hourly(data_dir, need))
    attach_hourly(data_dir, data)
    capital = 10_000.0
    data_end = ms(DATA_END)
    res: dict[str, Any] = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "universe_candidates": len(listing["candidates"]), "symbols_with_data": len(data),
                           "symbol_months_hourly": sum(len(v) for v in need.values()),
                           "params": p.__dict__, "round_trip_costs_pct": p.round_trip_costs * 100,
                           "min_avg72_apr_for_cost_test": p.cost_cover * p.round_trip_costs / (p.decay * p.holding_days / 365) * 100}
    runs = {}
    for name, (a, b) in (("in_sample", IS), ("oos", OOS)):
        r = simulate(data, p, capital=capital, start_ms=ms(a), end_ms=ms(b), data_end_ms=data_end)
        runs[name] = r
        res[name] = summarize_b(r, capital, p, a, b)
        res[name + "_by_year"] = _by_year(r.trades)
        res[name + "_top_symbols"] = _by_symbol(r.trades)[:15]
    import dataclasses
    res["sensitivity_is"] = []
    for n, ov in SENS.items():
        q = dataclasses.replace(p, **ov)
        r = simulate(data, q, capital=capital, start_ms=ms(IS[0]), end_ms=ms(IS[1]), data_end_ms=data_end)
        res["sensitivity_is"].append({"name": n, **summarize_b(r, capital, q, *IS)})
    o = res["oos"]
    why = []
    if not o["net_pnl"] > 0:
        why.append(f"neto prinos {o['net_pnl']:.2f} USDT nije pozitivan")
    if o["max_dd_pct_of_b_capital"] > 5:
        why.append(f"max DD {o['max_dd_pct_of_b_capital']:.2f} % kapitala za B > 5 %")
    if o["trades"] == 0:
        why.append("nema tradeova")
    res["acceptance"] = {"passed": not why, "reasons": why}
    res["oos_trades"] = [t.to_dict() for t in runs["oos"].trades]
    b_cap = capital * p.total_pct / 100
    equity_chart(out / "equity_b.png", {"B in-sample": [(t, b_cap + v) for t, v in runs["in_sample"].equity],
                                        "B OOS": [(t, b_cap + v) for t, v in runs["oos"].equity]},
                 "Strategija B – kapital namijenjen B (30 % od 10 000 USDT)")
    (out / "results.json").write_text(json.dumps(res, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    (out / "REPORT.md").write_text(render(res), encoding="utf-8")
    return res


def _by_year(trades) -> list[dict[str, Any]]:
    g: dict[str, list] = {}
    for t in trades:
        g.setdefault(datetime.fromtimestamp(t.entry_ms / 1000, tz=timezone.utc).strftime("%Y"), []).append(t)
    return [{"name": y, "trades": len(v), "funding": sum(t.funding for t in v), "basis": sum(t.basis_pnl for t in v),
             "fees": sum(t.fees for t in v), "pnl": sum(t.pnl_net for t in v)} for y, v in sorted(g.items())]


def _by_symbol(trades) -> list[dict[str, Any]]:
    g: dict[str, list] = {}
    for t in trades:
        g.setdefault(t.symbol, []).append(t)
    rows = [{"name": s, "trades": len(v), "pnl": sum(t.pnl_net for t in v), "funding": sum(t.funding for t in v),
             "basis": sum(t.basis_pnl for t in v)} for s, v in g.items()]
    return sorted(rows, key=lambda r: -abs(r["pnl"]))


def render(res: dict[str, Any]) -> str:
    acc, o, i = res["acceptance"], res["oos"], res["in_sample"]
    cols = [("name", "Razdoblje"), ("trades", "Tradeova"), ("net_pnl", "Neto PnL"), ("funding", "Funding"),
            ("basis_pnl", "Basis"), ("fees", "Fee"), ("return_on_b_capital_pct", "Povrat na kapital B %"),
            ("annual_return_on_b_capital_pct", "Godišnje %"), ("max_dd_pct_of_b_capital", "Max DD % (B)"),
            ("win_rate_pct", "Win %"), ("avg_hours", "Prosj. sati")]
    yc = [("name", "Godina"), ("trades", "n"), ("funding", "Funding"), ("basis", "Basis"), ("fees", "Fee"), ("pnl", "PnL")]
    L = ["# Strategija B – funding/basis arbitraža: backtest", "",
         f"*Generirano {res['generated']} iz `mxbot backtest --strategy B`. Brojevi nisu ručno upisani.*", "",
         "## Presuda", "",
         f"**{'PROLAZI' if acc['passed'] else 'NE PROLAZI'}** kriterije (OOS 2024-01 → 2026-10: pozitivan neto prinos "
         f"nakon troškova i max DD ≤ 5 % kapitala namijenjenog B)."
         + ("" if acc["passed"] else " Razlozi: " + "; ".join(acc["reasons"]) + "."), "",
         table([{"name": "OOS", **o}, {"name": "In-sample", **i}], cols), "",
         "Kapital namijenjen B je 30 % od 10 000 USDT, odnosno 3 000 USDT, što je maksimalna nominala spot noge (spec 6). Postoci se računaju na taj iznos. Na ukupni kapital bota prinos je 3,3 puta manji.", "",
         "![B](equity_b.png)", "",
         "## Koliko često uvjeti prolaze", "",
         f"- Trošak cijelog kruga (obje noge, ulaz i izlaz, fee i slippage): {fmt(res['round_trip_costs_pct'], 3)} % nominale. "
         f"Test troškova zato traži prosjek fundinga u 72 h od najmanje **{fmt(res['min_avg72_apr_for_cost_test'], 1)} % godišnje**, "
         "a ne samo predfiltar od 25 %.",
         f"- Univerzum point-in-time: {res['universe_candidates']} USDT perpova sa spot parom (uključeni i kasnije delistani). "
         f"Podatke ima {res['symbols_with_data']}, a 1h cijene preuzete su za {res['symbol_months_hourly']} simbol-mjeseci.",
         f"- OOS: od {o['checks']} provjera (svaki obračun fundinga za svaki simbol) rezultat filtera je "
         f"`{json.dumps(o['filters'])}`.",
         f"- In-sample filtri: `{json.dumps(i['filters'])}`.", "",
         f"Razlozi izlaza OOS: `{json.dumps(o['exit_reasons'])}`; in-sample: `{json.dumps(i['exit_reasons'])}`.", "",
         "## Po godinama", "", "OOS:", "", table(res["oos_by_year"], yc), "", "In-sample:", "",
         table(res["in_sample_by_year"], yc), "",
         "## Najveći doprinosi po simbolu (OOS)", "",
         table(res["oos_top_symbols"], [("name", "Simbol"), ("trades", "n"), ("pnl", "PnL"), ("funding", "Funding"),
                                        ("basis", "Basis")]), "",
         "## Osjetljivost (in-sample, samo informacija)", "",
         table(res["sensitivity_is"], [("name", "Postavka"), ("trades", "n"), ("net_pnl", "Neto PnL"),
                                       ("max_dd_pct_of_b_capital", "Max DD % (B)")]), "",
         "## Model i ograničenja (iskreno)", "",
         "- **Ulaz, izlaz i stop.** Ulaz i izlaz su na otvaranju 1h svijeće nakon obračuna fundinga. Fee je 0,1 % na spot i 0,05 % taker na perp, uz slippage od 5 bps po nozi na oba kraja. Ulaz u 5 dijelova modeliran je kao jedno izvršenje sa slippageom. Zaštitni stop je 20 % iznad ulaza, okida se po mark cijeni s dvostrukim slippageom, a spot noga se prodaje sat kasnije.",
         "- **Što nije modelirano.** Kretanje margina na +10 % ne mijenja PnL. ADL nema povijesnih podataka. Oznake monitoringa ne mogu se rekonstruirati unatrag. Najava delistinga (perpa ili spota, što prije) aproksimirana je s 7 dana prije zadnjeg dana trgovanja. Od tada nema novih ulaza, a otvorena pozicija se zatvara (bez ranijeg blokiranja, dakle bez gledanja u budućnost).",
         "- **Isključeni simboli.** Isključeni su 1000×-perpovi (npr. 1000PEPEUSDT), jer bi noge trebale omjer 1000:1. Često su to memecoini s visokim fundingom, pa je to vjerojatno konzervativno.",
         "- **Razdoblje.** Funding arhive su mjesečne, pa backtest završava 31. 10. 2026.",
         "- **v2.3.** Ranije istraživanje (v2.3) procijenilo je funding carry na oko 4 % godišnje uz vrlo mali drawdown. Ovdje je riječ o drugoj, strožoj izvedbi: spot + perp, test troškova i univerzum point-in-time.",
         ]
    return "\n".join(L) + "\n"
