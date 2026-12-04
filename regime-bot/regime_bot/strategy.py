"""Logika strategije — čiste funkcije koje dijele live bot i backtester.

Pravila (originalna implementacija mehanike opisane na njihovoj stranici):
  * BTC režim: BTC u odnosu na baznu liniju (prosjek dnevnih zatvaranja).
      BEAR  -> aktivni su samo shortovi (directional shorts)
      BULL  -> aktivni su samo breakout longovi
      NEUTRAL -> nema novih ulaza (osim ako trade_in_neutral = true)
  * Ulaz: proboj Donchian kanala + momentum (z-score) + 'stretch' filter
    (ne juri cijenu predaleko od EMA) + funding filter.
  * Stop: ATR stop (volatility-adaptive) s minimalnim i maksimalnim razmakom.
  * Obrana: breakeven, ATR trailing ("Gentle"), bliži trailing ("Tight"),
    50 % lock ("Halfway") ili 25–90 % lock vršnog profita ("Custom").
    Stop se pomiče samo u smjeru zaštite — nikad se ne olabavi.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import indicators as ind
from .config import DefenseCfg, FundingCfg, RegimeCfg, RiskCfg, SignalCfg

LONG, SHORT = "LONG", "SHORT"
BULL, BEAR, NEUTRAL = "BULL", "BEAR", "NEUTRAL"


# ----------------------------------------------------------------- značajke
@dataclass
class Features:
    atr: list
    ema: list
    dhi: list
    dlo: list
    mom: list
    stretch: list
    vol_ratio: list


def compute_features(h: list, l: list, c: list, v: list, s: SignalCfg) -> Features:
    a = ind.atr(h, l, c, s.atr_bars)
    e = ind.ema(c, s.ema_bars)
    return Features(
        atr=a,
        ema=e,
        dhi=ind.rolling_max_prev(h, s.breakout_bars),
        dlo=ind.rolling_min_prev(l, s.breakout_bars),
        mom=ind.momentum_z(c, a, s.momentum_bars),
        stretch=ind.stretch(c, e, a),
        vol_ratio=ind.volume_ratio(v, s.volume_bars),
    )


def warmup_bars(s: SignalCfg) -> int:
    return max(s.breakout_bars, s.momentum_bars, s.ema_bars * 3, s.atr_bars * 5, s.volume_bars) + 2


# -------------------------------------------------------------------- režim
@dataclass
class Regime:
    state: str = NEUTRAL
    btc: float = 0.0
    baseline: float = 0.0
    pct: float = 0.0

    def as_dict(self) -> dict:
        return {"state": self.state, "btc": self.btc, "baseline": self.baseline, "pct": self.pct}


def baseline_from_daily(daily_closes: list[float], days: int) -> float | None:
    """Prosjek zadnjih `days` ZAVRŠENIH dnevnih zatvaranja BTC-a."""
    if len(daily_closes) < days:
        return None
    window = daily_closes[-days:]
    return sum(window) / len(window)


def regime_from(btc_price: float, baseline: float | None, prev_state: str, rc: RegimeCfg) -> Regime:
    if not baseline or baseline <= 0 or btc_price <= 0:
        return Regime(NEUTRAL, btc_price, baseline or 0.0, 0.0)
    pct = (btc_price / baseline - 1.0) * 100.0
    if prev_state == BEAR and pct <= -rc.bear_disarm_pct:
        state = BEAR  # histereza: ostaje BEAR dok se BTC ne oporavi
    elif pct <= -rc.bear_arm_pct:
        state = BEAR
    elif pct >= rc.bull_min_pct:
        state = BULL
    else:
        state = NEUTRAL
    return Regime(state, btc_price, baseline, pct)


def side_allowed(side: str, regime_state: str, rc: RegimeCfg) -> bool:
    if side == SHORT:
        return regime_state == BEAR
    if regime_state == BULL:
        return True
    if regime_state == NEUTRAL:
        return rc.trade_in_neutral
    return rc.longs_in_bear  # BEAR


# -------------------------------------------------------------------- signal
@dataclass
class Decision:
    side: str | None
    status: str
    metrics: dict = field(default_factory=dict)
    score: float = 0.0


def funding_blocks(side: str, funding_8h_pct: float | None, fc: FundingCfg) -> bool:
    """True ako bi ulaz plaćao previsok funding (gužva na toj strani)."""
    if funding_8h_pct is None:
        return False
    if side == LONG:
        return funding_8h_pct > fc.max_long_funding_8h_pct
    return funding_8h_pct < -fc.max_short_funding_8h_pct


def evaluate(f: Features, c: list, i: int, regime_state: str, funding_8h_pct: float | None,
             s: SignalCfg, rc: RegimeCfg, fc: FundingCfg) -> Decision:
    """Procjena zadnje ZATVORENE svijeće i. Vraća smjer ili razlog zašto ne."""
    vals = (f.atr[i], f.ema[i], f.dhi[i], f.dlo[i], f.mom[i], f.stretch[i])
    if i < warmup_bars(s) - 2 or any(x is None for x in vals):
        return Decision(None, "zagrijavanje")
    atr_v, _, dhi, dlo, mom, st = vals
    close = c[i]
    vol_ok = s.min_volume_ratio <= 1.0 or (f.vol_ratio[i] or 0.0) >= s.min_volume_ratio
    m = {"close": close, "atr": atr_v, "mom": mom, "stretch": st,
         "dhi": dhi, "dlo": dlo, "funding8h": funding_8h_pct}

    candidates = []
    if close > dhi and mom >= s.min_momentum:
        candidates.append(LONG)
    if close < dlo and mom <= -s.min_momentum:
        candidates.append(SHORT)
    if not candidates:
        if close > dhi:
            return Decision(None, "proboj gore, slab momentum", m)
        if close < dlo:
            return Decision(None, "proboj dolje, slab momentum", m)
        return Decision(None, "čeka proboj", m)

    side = candidates[0]
    if not side_allowed(side, regime_state, rc):
        return Decision(None, f"{side} blokiran režimom {regime_state}", m)
    if side == LONG and st > s.max_stretch_atr:
        return Decision(None, f"prerastegnut (+{st:.1f} ATR)", m)
    if side == SHORT and st < -s.max_stretch_atr:
        return Decision(None, f"prerastegnut ({st:.1f} ATR)", m)
    if not vol_ok:
        return Decision(None, "slab volumen", m)
    if funding_blocks(side, funding_8h_pct, fc):
        return Decision(None, f"funding {funding_8h_pct:+.3f}%/8h — {side} preskupi", m)
    return Decision(side, f"SIGNAL {side}", m, score=abs(mom))


# --------------------------------------------------------------- stop i size
def initial_stop(side: str, entry: float, atr_v: float, r: RiskCfg) -> tuple[float, float]:
    """ATR stop ograničen na [min_stop_pct, max_stop_pct]. Vraća (stop, razmak_%)."""
    dist_pct = (r.stop_atr_mult * atr_v / entry) * 100.0 if entry > 0 else r.max_stop_pct
    dist_pct = min(max(dist_pct, r.min_stop_pct), r.max_stop_pct)
    if side == LONG:
        return entry * (1 - dist_pct / 100.0), dist_pct
    return entry * (1 + dist_pct / 100.0), dist_pct


def position_notional(stop_dist_pct: float, r: RiskCfg, min_notional: float,
                      canary_notional: float | None = None) -> tuple[float, str]:
    """Nominal pozicije: rizik / razmak stopa, ograničeno s max_notional_usd.

    Vraća (nominal, razlog). Nominal 0 znači preskoči.
    """
    notional = r.risk_per_trade_usd / (stop_dist_pct / 100.0)
    notional = min(notional, r.max_notional_usd)
    if canary_notional is not None:
        notional = min(notional, max(canary_notional, min_notional))
    if notional + 1e-9 < min_notional:
        return 0.0, (f"burza traži min. {min_notional:g} USDT nominala, "
                     f"a limit je {notional:.2f} USDT")
    return notional, ""


@dataclass
class StopUpdate:
    stop: float
    tag: str


def next_stop(side: str, entry: float, init_stop: float, cur_stop: float, peak: float,
              atr_v: float | None, dc: DefenseCfg, lock_mode: str, lock_pct: float,
              fee_pct: float) -> StopUpdate:
    """Izračunaj novi stop iz vršne cijene (peak). Nikad ne olabavljuje stop."""
    risk = abs(entry - init_stop)
    if risk <= 0:
        return StopUpdate(cur_stop, "")
    sign = 1.0 if side == LONG else -1.0
    gain = (peak - entry) * sign          # vršni otvoreni profit po jedinici
    gain_r = gain / risk
    best, tag = cur_stop, ""

    def consider(level: float, name: str):
        nonlocal best, tag
        if (level - best) * sign > 0:     # zaštitnije od trenutnog
            best, tag = level, name

    if gain_r >= dc.breakeven_at_r:
        consider(entry * (1 + sign * 2 * fee_pct / 100.0), "BE")
    if atr_v and gain_r >= dc.trail_activate_r:
        consider(peak - sign * dc.trail_atr_mult * atr_v, "TRAIL")
    if gain_r >= dc.lock_activate_r:
        if lock_mode == "tight" and atr_v:
            consider(peak - sign * dc.tight_trail_atr_mult * atr_v, "TIGHT")
        elif lock_mode == "halfway":
            consider(entry + sign * 0.5 * gain, "LOCK50")
        elif lock_mode == "custom":
            consider(entry + sign * (lock_pct / 100.0) * gain, f"LOCK{int(round(lock_pct))}")
    return StopUpdate(best, tag)


def r_multiple(side: str, entry: float, init_stop: float, price: float) -> float:
    risk = abs(entry - init_stop)
    if risk <= 0:
        return 0.0
    return ((price - entry) if side == LONG else (entry - price)) / risk
