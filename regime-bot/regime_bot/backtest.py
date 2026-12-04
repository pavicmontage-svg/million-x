"""Backtest iste strategije na povijesnim svijećama s Binancea.

  * signali se računaju na ZATVORENIM svijećama (kao live bot)
  * ulaz na otvaranju sljedeće svijeće: maker na razini signala ako cijena
    otvori na/ispod nje (long), inače taker do 'max_chase_atr' (+ slippage)
  * stop unutar svijeće: izlaz po stopu ili po otvaranju ako je gap (+ slippage)
  * trailing / profit lock računaju se na zatvaranju svijeće
  * funding se naplaćuje po stvarnoj povijesti funding stopa
  * faze: razdoblje se dijeli na N jednakih dijelova (P1, P2, P3 ...)
  * --optimize: pravi walk-forward — parametri se biraju na prošlim fazama i
    testiraju na sljedećoj (out-of-sample)
"""
from __future__ import annotations

import copy
import csv
import html
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

from .binance_client import BinanceFutures
from .config import Config
from .strategy import (BEAR, BULL, LONG, NEUTRAL, SHORT, compute_features, evaluate, initial_stop,
                       next_stop, position_notional, r_multiple, regime_from, warmup_bars)
from .util import utc_day, utc_str

DAY_MS = 86_400_000


# ==================================================================== podaci
@dataclass
class Series:
    symbol: str
    t: list
    o: list
    h: list
    l: list
    c: list
    v: list
    idx: dict = field(default_factory=dict)

    def __post_init__(self):
        self.idx = {t: i for i, t in enumerate(self.t)}


@dataclass
class FundingSeries:
    times: list
    rates: list
    hours: float = 8.0

    def rate_at(self, ts: int) -> float | None:
        """Zadnja namirena funding stopa u trenutku ts."""
        lo, hi = 0, len(self.times)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.times[mid] <= ts:
                lo = mid + 1
            else:
                hi = mid
        return self.rates[lo - 1] if lo > 0 else None


def _read_csv(path: Path) -> list[list[str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    return rows[1:]


def fetch_klines(client: BinanceFutures, symbol: str, interval: str, interval_ms: int,
                 start_ms: int, end_ms: int) -> list[list]:
    out: dict[int, list] = {}
    cur = start_ms
    while cur < end_ms:
        rows = client.klines(symbol, interval, limit=1500, start_time=cur, end_time=end_ms)
        if not rows:
            break
        for r in rows:
            out[int(r[0])] = r
        cur = int(rows[-1][0]) + interval_ms
        if len(rows) < 1500:
            break
        time.sleep(0.25)
    now = int(time.time() * 1000)
    return [out[k] for k in sorted(out) if int(out[k][6]) < now]


def fetch_funding(client: BinanceFutures, symbol: str, start_ms: int, end_ms: int) -> list[dict]:
    out: dict[int, dict] = {}
    cur = start_ms
    while cur < end_ms:
        rows = client.funding_history(symbol, start_time=cur, end_time=end_ms, limit=1000)
        if not rows:
            break
        for r in rows:
            out[int(r["fundingTime"])] = r
        cur = int(rows[-1]["fundingTime"]) + 1
        if len(rows) < 1000:
            break
        time.sleep(0.25)
    return [out[k] for k in sorted(out)]


def load_data(client: BinanceFutures, symbols: list[str], cfg: Config, start_ms: int, end_ms: int,
              data_dir: Path, log) -> tuple[dict[str, Series], dict[str, FundingSeries]]:
    """Skini (ili učitaj iz cachea) svijeće i funding za sve coinove + BTC."""
    data_dir.mkdir(parents=True, exist_ok=True)
    interval, I = cfg.bot.interval, cfg.interval_ms
    pre = max(warmup_bars(cfg.signals) * I, (cfg.regime.baseline_days + 2) * DAY_MS)
    fetch_from = start_ms - pre
    series: dict[str, Series] = {}
    funding: dict[str, FundingSeries] = {}
    for sym in dict.fromkeys(list(symbols) + ["BTCUSDT"]):
        kpath = data_dir / f"{sym}_{interval}.csv"
        rows = None
        if kpath.exists():
            cached = _read_csv(kpath)
            if cached and int(cached[0][0]) <= fetch_from + I and int(cached[-1][0]) >= end_ms - 2 * I:
                rows = [[int(r[0]), r[1], r[2], r[3], r[4], r[5]] for r in cached]
        if rows is None:
            log.info("Skidam svijeće %s (%s)…", sym, interval)
            raw = fetch_klines(client, sym, interval, I, fetch_from, end_ms)
            rows = [[int(r[0]), r[1], r[2], r[3], r[4], r[5]] for r in raw]
            with kpath.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["open_time", "open", "high", "low", "close", "volume"])
                w.writerows(rows)
        if not rows:
            log.warning("%s: nema povijesnih podataka — preskačem", sym)
            continue
        series[sym] = Series(sym, [int(r[0]) for r in rows], [float(r[1]) for r in rows],
                             [float(r[2]) for r in rows], [float(r[3]) for r in rows],
                             [float(r[4]) for r in rows], [float(r[5]) for r in rows])
        fpath = data_dir / f"{sym}_funding.csv"
        frows = None
        if fpath.exists():
            cached = _read_csv(fpath)
            if cached and int(cached[0][0]) <= start_ms + DAY_MS and int(cached[-1][0]) >= end_ms - DAY_MS:
                frows = cached
        if frows is None:
            raw = fetch_funding(client, sym, start_ms - DAY_MS, end_ms)
            frows = [[r["fundingTime"], r["fundingRate"]] for r in raw]
            with fpath.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["time", "rate"])
                w.writerows(frows)
        times = [int(r[0]) for r in frows]
        rates = [float(r[1]) for r in frows]
        gaps = sorted(b - a for a, b in zip(times, times[1:]))
        hours = (gaps[len(gaps) // 2] / 3_600_000) if gaps else 8.0
        funding[sym] = FundingSeries(times, rates, hours or 8.0)
    return series, funding


# ================================================================ simulacija
@dataclass
class BTrade:
    symbol: str
    side: str
    entry_t: int
    exit_t: int
    entry: float
    exit: float
    qty: float
    init_stop: float
    net: float
    r: float
    reason: str
    maker: bool


@dataclass
class SimResult:
    trades: list
    curve: list            # (vrijeme, kapital)
    start: int
    end: int
    initial: float
    missed: int = 0


def btc_baselines(btc: Series, I: int, days: int) -> list[float | None]:
    """Bazna linija za svaku BTC svijeću (samo završeni dani do zatvaranja svijeće)."""
    day_close: dict[int, float] = {}
    for t, c in zip(btc.t, btc.c):
        day_close[t // DAY_MS] = c        # zadnja svijeća u danu prepisuje
    day_keys = sorted(day_close)
    ends = [(k + 1) * DAY_MS for k in day_keys]
    closes = [day_close[k] for k in day_keys]
    prefix = [0.0]
    for x in closes:
        prefix.append(prefix[-1] + x)
    out: list[float | None] = []
    k = 0
    for t in btc.t:
        while k < len(ends) and ends[k] <= t + I:
            k += 1
        out.append((prefix[k] - prefix[k - days]) / days if k >= days else None)
    return out


def simulate(series: dict[str, Series], funding: dict[str, FundingSeries], cfg: Config,
             t_start: int, t_end: int, feats: dict | None = None,
             symbols: list[str] | None = None) -> SimResult:
    I = cfg.interval_ms
    sc, rc, fc, rk, dc = cfg.signals, cfg.regime, cfg.funding, cfg.risk, cfg.defense
    ex, bt = cfg.execution, cfg.backtest
    fee_m, fee_t, slip = ex.maker_fee_pct / 100, ex.taker_fee_pct / 100, bt.slippage_pct / 100
    symbols = [s for s in (symbols or cfg.bot.symbols) if s in series]
    if feats is None:
        feats = {s: compute_features(series[s].h, series[s].l, series[s].c, series[s].v, sc) for s in symbols}
    btc = series["BTCUSDT"]
    base = btc_baselines(btc, I, rc.baseline_days)
    timeline = sorted({t for s in symbols for t in series[s].t if t_start <= t < t_end})

    positions: dict[str, dict] = {}
    pending: list[tuple] = []
    trades: list[BTrade] = []
    curve: list[tuple] = []
    realized = 0.0
    regime_state = NEUTRAL
    cooldown: dict[str, int] = {}
    day_pnl: dict[str, float] = {}
    missed = 0

    def close(sym: str, p: dict, px: float, t_exit: int, reason: str):
        nonlocal realized
        fee = p["qty"] * px * fee_t
        gross = (px - p["entry"]) * p["qty"] * p["dir"]
        net = gross - p["fee"] - fee + p["funding"]
        realized += gross - fee                     # ulazna naknada i funding već su u realized
        trades.append(BTrade(sym, p["side"], p["t"], t_exit, p["entry"], px, p["qty"], p["init"],
                             net, r_multiple(p["side"], p["entry"], p["init"], px), reason, p["maker"]))
        d_key = utc_day(t_exit)
        day_pnl[d_key] = day_pnl.get(d_key, 0.0) + net
        cooldown[sym] = t_exit + sc.cooldown_bars * I
        positions.pop(sym, None)

    for t in timeline:
        bar_close = t + I
        # --- režim na zatvaranju ove svijeće
        j = btc.idx.get(t)
        if j is not None:
            regime_state = regime_from(btc.c[j], base[j], regime_state, rc).state

        # --- 1. ulazi iz signala prethodne svijeće (na otvaranju)
        for sym, side, sig_close, atr_v in pending:
            s = series[sym]
            i = s.idx.get(t)
            if i is None or sym in positions or len(positions) >= rk.max_positions:
                continue
            o = s.o[i]
            is_long = side == LONG
            entry, maker = None, False
            if ex.entry_style != "taker" and ((is_long and o <= sig_close) or (not is_long and o >= sig_close)):
                entry, maker = sig_close, True
            elif ex.entry_style in ("maker_then_taker", "taker"):
                cap = sig_close + ex.max_chase_atr * atr_v if is_long else sig_close - ex.max_chase_atr * atr_v
                if (is_long and o <= cap) or (not is_long and o >= cap):
                    entry = o * (1 + slip) if is_long else o * (1 - slip)
            if entry is None:
                missed += 1
                continue
            stop, dist = initial_stop(side, entry, atr_v, rk)
            notional, _ = position_notional(dist, rk, bt.min_notional_usd)
            if notional <= 0:
                continue
            qty = notional / entry
            fee = notional * (fee_m if maker else fee_t)
            realized -= fee
            positions[sym] = {"side": side, "dir": 1.0 if is_long else -1.0, "entry": entry, "qty": qty,
                              "init": stop, "stop": stop, "tag": "", "peak": entry, "t": t,
                              "fee": fee, "funding": 0.0, "maker": maker}
        pending = []

        # --- 2. pozicije: funding, stop unutar svijeće, obrana na zatvaranju
        for sym, p in list(positions.items()):
            s = series[sym]
            i = s.idx.get(t)
            if i is None:
                continue
            fs = funding.get(sym)
            if fs:
                for k in range(_first_at_or_after(fs.times, t), len(fs.times)):
                    ft = fs.times[k]
                    if ft >= bar_close:
                        break
                    if ft > p["t"]:
                        pay = -p["dir"] * p["qty"] * s.o[i] * fs.rates[k]
                        p["funding"] += pay
                        realized += pay
            is_long = p["dir"] > 0
            if is_long and s.l[i] <= p["stop"]:
                close(sym, p, min(s.o[i], p["stop"]) * (1 - slip), bar_close, p["tag"] or "STOP")
                continue
            if not is_long and s.h[i] >= p["stop"]:
                close(sym, p, max(s.o[i], p["stop"]) * (1 + slip), bar_close, p["tag"] or "STOP")
                continue
            p["peak"] = max(p["peak"], s.h[i]) if is_long else min(p["peak"], s.l[i])
            c = s.c[i]
            if bar_close - p["t"] >= rk.max_hold_hours * 3_600_000:
                close(sym, p, c * (1 - slip if is_long else 1 + slip), bar_close, "TIME")
                continue
            if rk.exit_on_regime_flip and ((is_long and regime_state == BEAR) or
                                           (not is_long and regime_state == BULL)):
                close(sym, p, c * (1 - slip if is_long else 1 + slip), bar_close, "REGIME")
                continue
            atr_v = feats[sym].atr[i]
            upd = next_stop(p["side"], p["entry"], p["init"], p["stop"], p["peak"], atr_v, dc,
                            dc.lock_mode, dc.lock_pct, ex.taker_fee_pct)
            if upd.tag and (upd.stop - p["stop"]) * p["dir"] > 0:
                if abs(upd.stop - p["stop"]) / p["stop"] * 100 >= dc.min_stop_move_pct:
                    if (c - upd.stop) * p["dir"] <= 0:
                        close(sym, p, c * (1 - slip if is_long else 1 + slip), bar_close, upd.tag)
                        continue
                    p["stop"], p["tag"] = upd.stop, upd.tag

        # --- 3. signali na zatvaranju svijeće
        today = utc_day(bar_close)
        halted = day_pnl.get(today, 0.0) <= -rk.max_daily_loss_usd
        if not halted and bar_close < t_end:
            cands = []
            for sym in symbols:
                if sym in positions or cooldown.get(sym, 0) > bar_close:
                    continue
                s = series[sym]
                i = s.idx.get(t)
                if i is None:
                    continue
                fs = funding.get(sym)
                rate = fs.rate_at(bar_close) if fs else None
                f8h = rate * 100 * 8 / fs.hours if rate is not None else None
                dec = evaluate(feats[sym], s.c, i, regime_state, f8h, sc, rc, fc)
                if dec.side:
                    cands.append((dec.score, sym, dec))
            cands.sort(key=lambda x: -x[0])
            free = rk.max_positions - len(positions)
            for _, sym, dec in cands[:max(0, free)]:
                pending.append((sym, dec.side, dec.metrics["close"], dec.metrics["atr"]))

        # --- 4. kapital (s nerealiziranim)
        unreal = 0.0
        for sym, p in positions.items():
            i = series[sym].idx.get(t)
            if i is not None:
                unreal += (series[sym].c[i] - p["entry"]) * p["qty"] * p["dir"]
        curve.append((bar_close, bt.initial_equity_usd + realized + unreal))

    # zatvori ostatak na kraju razdoblja
    for sym, p in list(positions.items()):
        s = series[sym]
        last_i = max((i for t, i in s.idx.items() if t < t_end), default=None)
        if last_i is not None:
            close(sym, p, s.c[last_i], min(t_end, s.t[last_i] + I), "END")
    if curve:
        curve[-1] = (curve[-1][0], bt.initial_equity_usd + realized)
    return SimResult(trades, curve, t_start, t_end, bt.initial_equity_usd, missed)


def _first_at_or_after(times: list, ts: int) -> int:
    lo, hi = 0, len(times)
    while lo < hi:
        mid = (lo + hi) // 2
        if times[mid] < ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


# ================================================================= metrike
def metrics(trades: list[BTrade], curve: list, initial: float, start: int, end: int) -> dict:
    n = len(trades)
    wins = [t.net for t in trades if t.net > 0]
    losses = [t.net for t in trades if t.net <= 0]
    gw, gl = sum(wins), -sum(losses)
    net = gw - gl
    pf = (gw / gl) if gl > 0 else (math.inf if gw > 0 else None)
    peak, mdd = initial, 0.0
    for _, eq in curve:
        peak = max(peak, eq)
        if peak > 0:
            mdd = max(mdd, (peak - eq) / peak * 100)
    # drawdown u R (neovisno o veličini pozicije)
    cum, peak_r, mdd_r = 0.0, 0.0, 0.0
    for t in sorted(trades, key=lambda x: x.exit_t):
        cum += t.r
        peak_r = max(peak_r, cum)
        mdd_r = max(mdd_r, peak_r - cum)
    years = max((end - start) / (365 * DAY_MS), 1e-9)
    ret = net / initial * 100 if initial else 0.0
    ann = ((1 + ret / 100) ** (1 / years) - 1) * 100 if ret > -100 else -100.0
    return {
        "trades": n, "win_rate": (len(wins) / n * 100) if n else None, "pf": pf, "net": net,
        "ret_pct": ret, "ann_pct": ann, "max_dd_pct": mdd,
        "calmar": (ann / mdd) if mdd > 0 else None,
        "total_r": sum(t.r for t in trades), "avg_r": (sum(t.r for t in trades) / n) if n else None,
        "max_dd_r": mdd_r, "maker_share": (sum(1 for t in trades if t.maker) / n * 100) if n else None,
        "longs": sum(1 for t in trades if t.side == LONG), "shorts": sum(1 for t in trades if t.side == SHORT),
    }


def phase_bounds(start: int, end: int, phases: int) -> list[tuple[int, int]]:
    step = (end - start) // phases
    out = []
    for k in range(phases):
        a = start + k * step
        b = end if k == phases - 1 else start + (k + 1) * step
        out.append((a, b))
    return out


def by_phase(res: SimResult, phases: int) -> list[dict]:
    out = []
    for a, b in phase_bounds(res.start, res.end, phases):
        tr = [t for t in res.trades if a <= t.exit_t - 1 < b]
        cv = [(t, e) for t, e in res.curve if a < t <= b]
        start_eq = next((e for t, e in reversed(res.curve) if t <= a), res.initial)
        m = metrics(tr, cv, start_eq, a, b)
        m.update({"from": a, "to": b})
        out.append(m)
    return out


# ============================================================ walk-forward
GRID = {"breakout_bars": (24, 48, 72), "stop_atr_mult": (1.5, 2.0, 3.0), "lock_pct": (50.0, 65.0, 80.0)}


def _with_params(cfg: Config, bb: int, sm: float, lp: float) -> Config:
    c = copy.deepcopy(cfg)
    c.signals.breakout_bars, c.risk.stop_atr_mult, c.defense.lock_pct = bb, sm, lp
    if c.defense.lock_mode != "custom":
        c.defense.lock_mode = "custom"
    return c


def walk_forward(series, funding, cfg: Config, start: int, end: int, log) -> dict:
    phases = phase_bounds(start, end, cfg.backtest.phases)
    feat_cache: dict[int, dict] = {}

    def feats_for(c: Config) -> dict:
        bb = c.signals.breakout_bars
        if bb not in feat_cache:
            feat_cache[bb] = {s: compute_features(series[s].h, series[s].l, series[s].c, series[s].v, c.signals)
                              for s in c.bot.symbols if s in series}
        return feat_cache[bb]

    combos = [(bb, sm, lp) for bb in GRID["breakout_bars"] for sm in GRID["stop_atr_mult"] for lp in GRID["lock_pct"]]
    oos_trades, steps = [], []
    for k in range(1, len(phases)):
        tr_start, tr_end = phases[0][0], phases[k][0]
        best, best_key = None, None
        for bb, sm, lp in combos:
            c = _with_params(cfg, bb, sm, lp)
            r = simulate(series, funding, c, tr_start, tr_end, feats_for(c))
            m = metrics(r.trades, r.curve, r.initial, tr_start, tr_end)
            if m["trades"] < 15 or m["pf"] is None:
                continue
            key = (min(m["pf"], 10.0), m["total_r"])
            if best_key is None or key > best_key:
                best, best_key = (bb, sm, lp), key
        if best is None:
            best = (cfg.signals.breakout_bars, cfg.risk.stop_atr_mult, cfg.defense.lock_pct)
            log.info("Faza P%d: premalo tradeova za izbor — koristim postavke iz configa", k + 1)
        c = _with_params(cfg, *best)
        a, b = phases[k]
        r = simulate(series, funding, c, a, b, feats_for(c))
        m = metrics(r.trades, r.curve, r.initial, a, b)
        m.update({"from": a, "to": b, "params": best})
        steps.append(m)
        oos_trades.extend(r.trades)
    return {"steps": steps, "oos": metrics(oos_trades, [], cfg.backtest.initial_equity_usd,
                                            phases[1][0] if len(phases) > 1 else start, end)}


# =================================================================== izvještaj
def _f(v, dec=2, suffix=""):
    if v is None:
        return "–"
    if isinstance(v, float) and math.isinf(v):
        return "∞"
    return f"{v:,.{dec}f}{suffix}"


def format_table(rows: list[dict], label_fn) -> str:
    head = f"{'Faza':<8}{'Razdoblje':<26}{'Trade':>7}{'Uspj.':>8}{'PF':>7}{'Neto $':>10}{'Neto R':>9}{'MaxDD':>8}"
    lines = [head, "-" * len(head)]
    for k, m in enumerate(rows):
        lines.append(f"{label_fn(k):<8}{utc_day(m['from']) + ' → ' + utc_day(m['to']):<26}{m['trades']:>7}"
                     f"{_f(m['win_rate'], 0, '%'):>8}{_f(m['pf']):>7}{_f(m['net'], 2):>10}"
                     f"{_f(m['total_r'], 1):>9}{_f(m['max_dd_pct'], 1, '%'):>8}")
    return "\n".join(lines)


def write_outputs(out_dir: Path, res: SimResult, total: dict, phases: list[dict], wf: dict | None,
                  cfg: Config) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "trades.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["entry_utc", "exit_utc", "symbol", "side", "entry", "exit", "qty", "net_usd", "r", "reason", "maker"])
        for t in res.trades:
            w.writerow([utc_str(t.entry_t), utc_str(t.exit_t), t.symbol, t.side, f"{t.entry:.8g}",
                        f"{t.exit:.8g}", f"{t.qty:.8g}", f"{t.net:.4f}", f"{t.r:.3f}", t.reason, int(t.maker)])
    with (out_dir / "equity.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "equity_usd"])
        for t, e in res.curve:
            w.writerow([utc_str(t), f"{e:.4f}"])
    # jednostavan HTML izvještaj s krivuljom u R
    pts, cum = [], 0.0
    for t in sorted(res.trades, key=lambda x: x.exit_t):
        cum += t.r
        pts.append((t.exit_t, cum))
    svg = ""
    if len(pts) >= 2:
        x0, x1 = res.start, res.end
        ys = [0.0] + [p[1] for p in pts]
        y0, y1 = min(ys), max(ys)
        if y1 - y0 < 1e-9:
            y1 = y0 + 1
        W, H = 900, 260
        sx = lambda x: 40 + (x - x0) / (x1 - x0) * (W - 50)
        sy = lambda y: 10 + (y1 - y) / (y1 - y0) * (H - 30)
        path = f"M{sx(x0):.1f},{sy(0):.1f} " + " ".join(f"L{sx(x):.1f},{sy(y):.1f}" for x, y in pts)
        zero = sy(0)
        bands = "".join(
            f'<line x1="{sx(a):.1f}" x2="{sx(a):.1f}" y1="10" y2="{H - 20}" stroke="#C9D1D9" stroke-dasharray="4 4"/>'
            f'<text x="{sx(a) + 4:.1f}" y="{H - 6}" font-size="12" fill="#5E6B78">P{k + 1}</text>'
            for k, (a, _) in enumerate(phase_bounds(res.start, res.end, cfg.backtest.phases)))
        svg = (f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Kumulativni R kroz vrijeme">'
               f'{bands}<line x1="40" x2="{W - 10}" y1="{zero:.1f}" y2="{zero:.1f}" stroke="#9AA3AD"/>'
               f'<text x="4" y="{zero + 4:.1f}" font-size="12" fill="#5E6B78">0R</text>'
               f'<text x="4" y="22" font-size="12" fill="#5E6B78">{y1:+.1f}R</text>'
               f'<path d="{path}" fill="none" stroke="#2F5BD3" stroke-width="2"/></svg>')

    def row(label, m):
        return (f"<tr><td>{html.escape(label)}</td><td>{utc_day(m['from'])} – {utc_day(m['to'])}</td>"
                f"<td>{m['trades']}</td><td>{_f(m['win_rate'], 0, ' %')}</td><td>{_f(m['pf'])}</td>"
                f"<td>{_f(m['net'], 2)}</td><td>{_f(m['total_r'], 1)}</td><td>{_f(m['max_dd_pct'], 1, ' %')}</td></tr>")

    rows = "".join(row(f"P{k + 1}", m) for k, m in enumerate(phases))
    wf_html = ""
    if wf and wf["steps"]:
        wf_rows = "".join(row(f"P{k + 2} (OOS)", m) + f"<tr><td></td><td colspan=7 class=mut>parametri iz prošlih faza: "
                          f"breakout {m['params'][0]} svijeća, stop {m['params'][1]} ATR, lock {m['params'][2]:.0f} %</td></tr>"
                          for k, m in enumerate(wf["steps"]))
        o = wf["oos"]
        wf_html = (f"<h2>Walk-forward (izvan uzorka)</h2><p class=mut>Parametri se biraju samo na prošlim fazama "
                   f"i testiraju na sljedećoj. Ovo je pošteniji test od backtesta na cijelom razdoblju.</p>"
                   f"<table><tr><th>Faza</th><th>Razdoblje</th><th>Tradeovi</th><th>Uspješnost</th><th>PF</th>"
                   f"<th>Neto USDT</th><th>Neto R</th><th>MaxDD</th></tr>{wf_rows}</table>"
                   f"<p>Ukupno izvan uzorka: {o['trades']} tradeova, PF {_f(o['pf'])}, {_f(o['total_r'], 1)}R.</p>")
    t = total
    doc = f"""<!DOCTYPE html><html lang="hr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Backtest — Regime Bot</title>
<style>body{{font:15px/1.5 "Bahnschrift","DIN Alternate","Segoe UI",system-ui,sans-serif;background:#EEF1F4;color:#18212B;
margin:0;padding:20px;font-variant-numeric:tabular-nums}}main{{max-width:960px;margin:0 auto}}
h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:17px;margin:28px 0 8px}}.mut{{color:#5E6B78}}
.big{{display:flex;flex-wrap:wrap;gap:8px 32px;margin:16px 0}}.big div b{{display:block;font-size:26px}}
table{{border-collapse:collapse;width:100%;background:#fff;border:1px solid #D5DBE1;border-radius:8px}}
td,th{{padding:7px 10px;text-align:right;border-bottom:1px solid #EDF0F3;white-space:nowrap}}td:first-child,th:first-child{{text-align:left}}
th{{color:#5E6B78;font-weight:500}}.box{{background:#fff;border:1px solid #D5DBE1;border-radius:8px;padding:10px}}
.scroll{{overflow-x:auto}}</style></head><body><main>
<h1>Backtest: {html.escape(", ".join(s.replace("USDT", "") for s in cfg.bot.symbols))}</h1>
<p class=mut>{utc_day(res.start)} – {utc_day(res.end)}, svijeće {cfg.bot.interval}, do {cfg.risk.max_notional_usd:g} USDT po tradeu,
naknade {cfg.execution.maker_fee_pct:g} % / {cfg.execution.taker_fee_pct:g} %, slippage {cfg.backtest.slippage_pct:g} %.
Prošli rezultati ne jamče buduće.</p>
<div class=big><div><b>{_f(t['total_r'], 1)}R</b>neto u R</div><div><b>{_f(t['pf'])}</b>profit faktor</div>
<div><b>{_f(t['win_rate'], 0, ' %')}</b>uspješnih</div><div><b>{t['trades']}</b>tradeova ({t['longs']} long, {t['shorts']} short)</div>
<div><b>{_f(t['net'], 2)} USDT</b>neto ({_f(t['ret_pct'], 2, ' %')} na {res.initial:g} USDT)</div>
<div><b>{_f(t['max_dd_r'], 1)}R</b>najveći pad u R</div></div>
<div class=box>{svg or '<p class=mut>Premalo tradeova za krivulju.</p>'}</div>
<h2>Po fazama</h2><div class=scroll><table><tr><th>Faza</th><th>Razdoblje</th><th>Tradeovi</th><th>Uspješnost</th>
<th>PF</th><th>Neto USDT</th><th>Neto R</th><th>MaxDD</th></tr>{rows}</table></div>
{wf_html}
<p class=mut>Propušteni ulazi (cijena pobjegla): {res.missed}. Udio maker ulaza: {_f(t['maker_share'], 0, ' %')}.
Detalji: trades.csv i equity.csv u istoj mapi.</p></main></body></html>"""
    path = out_dir / "report.html"
    path.write_text(doc, encoding="utf-8")
    return path


def run_backtest(cfg: Config, months: int | None, optimize: bool, out_dir: Path, data_dir: Path, log,
                 client: BinanceFutures | None = None, end_ms: int | None = None,
                 data: tuple | None = None) -> dict:
    I = cfg.interval_ms
    end = end_ms or (int(time.time() * 1000) // I) * I
    start = end - int((months or cfg.backtest.months) * 30.4375 * DAY_MS)
    start = (start // I) * I
    if data is None:
        client = client or BinanceFutures("https://fapi.binance.com")
        series, funding = load_data(client, cfg.bot.symbols, cfg, start, end, data_dir, log)
    else:
        series, funding = data
    if "BTCUSDT" not in series:
        raise SystemExit("Nema BTC podataka — režim se ne može izračunati.")
    log.info("Simuliram %s → %s …", utc_day(start), utc_day(end))
    res = simulate(series, funding, cfg, start, end)
    total = metrics(res.trades, res.curve, res.initial, start, end)
    phases = by_phase(res, cfg.backtest.phases)
    wf = walk_forward(series, funding, cfg, start, end, log) if optimize and cfg.backtest.phases > 1 else None
    report = write_outputs(out_dir, res, total, phases, wf, cfg)
    print()
    print(format_table(phases, lambda k: f"P{k + 1}"))
    print("-" * 83)
    print(f"Ukupno: {total['trades']} tradeova ({total['longs']} long / {total['shorts']} short), "
          f"uspješnost {_f(total['win_rate'], 0, '%')}, PF {_f(total['pf'])}, "
          f"{_f(total['total_r'], 1)}R, neto {_f(total['net'], 2)} USDT ({_f(total['ret_pct'], 2, '%')}), "
          f"MaxDD {_f(total['max_dd_pct'], 1, '%')} / {_f(total['max_dd_r'], 1)}R, Calmar {_f(total['calmar'])}")
    profitable_all = all((m["net"] or 0) > 0 for m in phases if m["trades"])
    print(f"Profitabilno u svim fazama: {'DA' if profitable_all and total['trades'] else 'NE'}")
    if wf:
        print()
        print("Walk-forward (izvan uzorka):")
        print(format_table(wf["steps"], lambda k: f"P{k + 2}"))
        for k, m in enumerate(wf["steps"]):
            bb, sm, lp = m["params"]
            print(f"  P{k + 2}: breakout {bb}, stop {sm} ATR, lock {lp:.0f} % (izabrano na prošlim fazama)")
    print(f"\nIzvještaj: {report}")
    return {"result": res, "total": total, "phases": phases, "wf": wf, "report": report}
