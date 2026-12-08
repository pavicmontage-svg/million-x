"""The AI assistant: grounded explanations and Q&A in Croatian, plus an optional veto-only second opinion.

Every request carries a compact snapshot of the bot's real state (portfolio, positions, recent decisions,
regimes, risk utilisation, performance). The system prompt forbids inventing numbers, giving investment
promises, recommending more risk, or claiming to act. The model has no tools: it cannot trade or change
settings. In ``veto_only`` review mode its only possible effect is to stop a trade the Risk Manager has
already approved; when the model is unavailable or answers ambiguously the deterministic decision stands.
"""
from __future__ import annotations

import json
import re

from ..backtest.metrics import compute_metrics
from ..core.types import Decision, TradeRecord
from .llm import LLMError, LLMHub, LLMResult

RULES = """Ti si AI analitičar unutar aplikacije Quant Titan, sustava za algoritamsko trgovanje Binance USDT-M futuresima.
Korisnik nije programer: odgovaraj na hrvatskom, kratko, jasno i konkretno, bez žargona (ako koristiš pojam, objasni ga u pola rečenice).
Pravila koja uvijek vrijede:
1. Koristi isključivo podatke iz bloka PODACI. Ako nešto nije u podacima, reci da to ne znaš. Nikad ne izmišljaj cijene, brojeve ni rezultate.
2. Ne obećavaj zaradu i ne daj investicijske savjete. Prošli i simulirani rezultati ne jamče buduće.
3. Ne možeš otvarati ni zatvarati tradeove ni mijenjati postavke. Ako korisnik to traži, reci gdje to sam može napraviti u aplikaciji.
4. Nikad ne predlaži veći rizik, veću polugu, isključivanje stop-lossa ili circuit breakera.
5. R je iznos koji bot riskira po tradeu (do stop-lossa). Režim tržišta određuje koji engine smije trgovati.
6. Način rada PAPER znači simulirano trgovanje bez pravog novca."""

REVIEW_RULES = """Ti si oprezni drugi recenzent za predloženi trade koji je Risk Manager već odobrio.
Smiješ samo ZAUSTAVITI trade ako u PODACIMA vidiš konkretan razlog (npr. engine signal je proturječan režimu tržišta, troškovi su preveliki u odnosu na cilj, tržište je nesigurno, upravo je bio niz gubitaka na tom paru).
Ne smiješ predlagati veći rizik ni drugi trade. Ako nemaš jasan razlog, odgovori OK.
Odgovori ISKLJUČIVO jednim JSON objektom: {"verdict": "OK" ili "VETO", "reason": "jedna rečenica na hrvatskom"}"""


def _r(x, d=4):
    try:
        return round(float(x), d)
    except (TypeError, ValueError):
        return x


class Assistant:
    def __init__(self, trader, hub: LLMHub) -> None:
        self.trader = trader
        self.hub = hub

    # ------------------------------------------------------------------ context
    def snapshot(self, *, decisions: int = 8, trades: int = 10) -> dict:
        t = self.trader
        st = t.status()
        pf = st["portfolio"]
        recs = [TradeRecord(**x) for x in t.db.trades(500)]
        m = compute_metrics(recs, t.cfg.system.paper_starting_equity, breakdowns=True) if recs else {"trades": 0}
        risk = t.risk.report(t.pf)["utilisation"]
        return {
            "nacin_rada": st["mode"], "mjesto_izvrsenja": st["venue"], "timeframe": st.get("timeframe"), "pauzirano": st["paused"],
            "racun": {"equity": _r(pf["equity"], 2), "balance": _r(pf["balance"], 2), "nerealizirano": _r(pf["unrealized"], 2),
                      "dnevni_pnl": st["pnl"]["daily"], "tjedni_pnl": st["pnl"]["weekly"], "mjesecni_pnl": st["pnl"]["monthly"],
                      "pad_od_vrha_pct": pf["drawdown_pct"], "otvoreni_rizik": _r(pf["open_risk"], 2)},
            "aktivni_circuit_breakeri": {k: v.get("reason") for k, v in (st.get("breakers") or {}).items()},
            "rizik": {k: risk[k] for k in ("open_risk_pct", "open_risk_limit_pct", "daily_loss_pct", "daily_limit_pct",
                                           "weekly_loss_pct", "weekly_limit_pct", "consecutive_losses", "max_consecutive_losses",
                                           "drawdown_multiplier") if k in risk},
            "otvorene_pozicije": [{"par": p["symbol"], "smjer": p["direction"], "engine": p["engine"], "setup": p["setup"],
                                   "ulaz": p["entry_price"], "stop": p["stop"], "pocetni_stop": p["initial_stop"],
                                   "ciljevi": [x["price"] for x in p["targets"]], "ostvareno_tp": p["tp_hits"],
                                   "nerealizirano_usdt": _r(p.get("unrealized"), 2), "cijena_sada": p.get("mark")}
                                  for p in st["positions"][:6]],
            "rezimi_trzista": st.get("regimes"), "trziste_sazetak": st.get("market"),
            "zadnje_odluke": [{"vrijeme_ms": d["ts"], "par": d["symbol"], "ishod": d["outcome"], "engine": d.get("engine"),
                               "smjer": d.get("direction"), "razlozi": (d.get("reasons") or [])[:4] + (d.get("risk_reasons") or [])[:2]}
                              for d in t.db.decisions(decisions, actionable_only=True)],
            "zadnji_tradeovi": [{"par": x["symbol"], "smjer": x["direction"], "engine": x["engine"], "rezultat_usdt": _r(x["net_pnl"], 2),
                                 "R": _r(x["r_multiple"], 2), "izlaz": x["exit_reason"], "nacin": x["mode"]}
                                for x in t.db.trades(trades)],
            "statistika": {k: m.get(k) for k in ("trades", "net_pnl", "win_rate", "profit_factor", "expectancy_r", "max_drawdown_pct", "fees")},
            "po_engineu": {k: {"tradeova": v["trades"], "prosjek_R": v["expectancy_r"]} for k, v in (m.get("by_engine") or {}).items()},
        }

    @staticmethod
    def _prompt(question: str, data: dict, history: list[dict] | None = None) -> str:
        h = ""
        for turn in (history or [])[-6:]:
            role = "Korisnik" if turn.get("role") == "user" else "Asistent"
            h += f"{role}: {str(turn.get('text', ''))[:1200]}\n"
        return (f"PODACI (stvarno stanje bota):\n{json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                + (f"DOSADAŠNJI RAZGOVOR:\n{h}\n" if h else "") + f"PITANJE: {question.strip()[:2000]}")

    # ------------------------------------------------------------------ tasks
    async def chat(self, question: str, history: list[dict] | None = None) -> LLMResult:
        if not question or not question.strip():
            raise LLMError("pitanje je prazno")
        return await self.hub.complete(RULES, self._prompt(question, self.snapshot(), history))

    async def explain_decision(self, decision: dict) -> LLMResult:
        data = {"odluka": {k: decision.get(k) for k in ("symbol", "outcome", "regime", "engine", "setup", "direction", "confidence",
                                                         "entry", "stop", "costs", "net_edge_r", "edge_samples", "exploration",
                                                         "engine_views", "reasons", "risk_verdict", "risk_reasons", "status")},
                "stanje": self.snapshot(decisions=0, trades=3)}
        return await self.hub.complete(RULES, self._prompt(
            "Objasni ovu odluku bota običnim jezikom: što je bot vidio, zašto je odlučio baš tako i što to znači za korisnika. "
            "Najviše 8 rečenica.", data))

    async def explain_trade(self, trade: dict) -> LLMResult:
        data = {"trade": {k: trade.get(k) for k in ("symbol", "direction", "engine", "setup", "regime", "entry_price", "exit_price",
                                                     "qty", "gross_pnl", "fees", "funding", "slippage_cost", "net_pnl", "r_multiple",
                                                     "exit_reason", "opened_ts", "closed_ts", "mode")},
                "izlazi": (trade.get("meta") or {}).get("exits"), "stop_i_ciljevi": {k: (trade.get("meta") or {}).get(k) for k in ("stop", "targets")}}
        return await self.hub.complete(RULES, self._prompt(
            "Objasni ovaj trade: kako je otvoren, kako je zatvoren, koliko je zaradio ili izgubio i zašto, uključujući troškove. "
            "Najviše 8 rečenica.", data))

    async def explain_research(self, job: dict) -> LLMResult:
        res = job.get("result") or {}
        slim = {k: v for k, v in res.items() if k not in ("trades", "equity_curve", "folds")}
        if "folds" in res:
            slim["krugovi"] = [{"test": f.get("test"), "odabrano": f.get("chosen")} for f in res["folds"]][:12]
        data = {"vrsta_testa": job.get("kind"), "rezultat": slim}
        return await self.hub.complete(RULES, self._prompt(
            "Objasni rezultat ovog testa strategije: je li dobar ili loš, koliko je pouzdan (broj tradeova, interval pouzdanosti) "
            "i što bi bio razuman sljedeći korak u istraživanju. Bez obećanja zarade. Najviše 10 rečenica.", data))

    async def daily_summary(self) -> LLMResult:
        return await self.hub.complete(RULES, self._prompt(
            "Napiši kratak sažetak dana: kako stoji račun, što je bot radio i zašto (ili zašto nije trgovao), "
            "stanje rizika i na što obratiti pažnju. Najviše 10 rečenica, u odlomcima.", self.snapshot(decisions=15, trades=15)))

    async def review(self, d: Decision) -> dict:
        """Second opinion on an already risk-approved decision. Returns {"verdict": OK|VETO, "reason", ...}."""
        data = {"predlozeni_trade": {"par": d.symbol, "smjer": d.direction.value, "engine": d.engine, "setup": d.setup,
                                     "rezim": d.regime, "pouzdanost": d.confidence, "ulaz": d.entry, "stop": d.stop,
                                     "ciljevi": [t.price for t in d.targets], "troskovi_R": d.costs.get("total_r"),
                                     "ocekivano_R_nakon_troskova": _r(d.expected_r, 3), "dokazi_tradeova": d.edge_samples,
                                     "pogled_enginea": d.engine_views, "razlozi": d.reasons[:6]},
                "stanje": self.snapshot(decisions=5, trades=8)}
        c = self.trader.cfg.ai
        res = await self.hub.complete(REVIEW_RULES, json.dumps(data, ensure_ascii=False, default=str),
                                      max_tokens=256, timeout=c.review_timeout_s)
        return parse_review(res.text) | {"provider": res.provider, "model": res.model}


def parse_review(text: str) -> dict:
    """Strict parse; anything that is not an explicit VETO counts as OK (the AI can only make the bot safer)."""
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            verdict = str(d.get("verdict", "")).strip().upper()
            if verdict in ("OK", "VETO"):
                return {"verdict": verdict, "reason": str(d.get("reason", ""))[:300], "parsed": True}
        except (ValueError, AttributeError):
            pass
    return {"verdict": "OK", "reason": "odgovor modela nije bio jasan — odluka sustava ostaje", "parsed": False}
