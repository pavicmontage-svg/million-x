# Strategija C – VWAP 15m (C1 i C2): backtest i validacija

*Generirano 2026-11-29T00:49:54+00:00 iz `mxbot backtest --strategy C`. Brojevi nisu ručno upisani.*

## Presuda

- **C1: NE PROLAZI** – expectancy -0.068R nije > 0; profit factor 0.8218871921114449 < 1.3
- **C2: NE PROLAZI** – premalo tradeova (85 < 100); expectancy -0.170R nije > 0; profit factor 0.6483801410490087 < 1.3

Kriteriji (OOS 2024 → danas, nakon svih troškova, rizik 0,2 %): expectancy > 0, PF ≥ 1,3, max DD ≤ 10 %, ≥ 100 tradeova; C1 i C2 se ocjenjuju odvojeno. Strategija koja ne prođe ostaje `enabled: false`.

## C1

### OOS (zamrznuta osnovna postavka)

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OOS | 503 | -0.07 | 0.82 | 33.40 | 7.24 | -2.37 | -0.92 | 806.72 | 7.93 |

Monte Carlo (OOS tradeovi, s ponavljanjem): max DD p50 8.49 %, p95 11.88 %, kill switch 0 % simulacija. 10. 10. 2025.: 0.00 %.

Po simbolu: BTCUSDT n=173 exp -0.063R, ETHUSDT n=330 exp -0.071R

### Koliko je signala uklonio svaki filtar

- In-sample, filtri signala (redom): `{"setups": 40383, "removed_incomplete_vwap": 75, "removed_time_window": 5886, "removed_regime": 26742, "removed_weekly_vwap": 1598, "signals": 6082}`
- In-sample, filtri prije ulaza (troškovi, R:R, funding, risk limiti): `{"signals": 6082, "cost_filter": 1976, "funding_filter": 315, "entered": 806, "symbol_owned": 204, "loss_streak_pause": 247, "max_entries_per_day": 9, "outside_period": 2525}`
- OOS, filtri signala: `{"setups": 40383, "removed_incomplete_vwap": 75, "removed_time_window": 5886, "removed_regime": 26742, "removed_weekly_vwap": 1598, "signals": 6082}`
- OOS, filtri prije ulaza: `{"signals": 6082, "outside_period": 3557, "entered": 503, "cost_filter": 1678, "symbol_owned": 150, "loss_streak_pause": 170, "funding_filter": 20, "max_entries_per_day": 4}`

### In-sample 2020–2023: osnovna + varijante iz tablice

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OSNOVNA (spec) | 806 | -0.03 | 0.92 | 34.12 | 10.77 | -0.75 | -0.32 | 1 211.88 | 19.19 |
| c1_limit_at_vwap | 690 | -0.03 | 0.93 | 29.57 | 7.91 | -0.66 | -0.23 | 1 135.42 | 15.91 |
| c1_breakeven_1.5r | 801 | -0.03 | 0.91 | 32.83 | 10.39 | -0.79 | -0.34 | 1 218.35 | 18.95 |
| c1_no_breakeven | 799 | -0.03 | 0.91 | 32.92 | 10.25 | -0.77 | -0.33 | 1 219.19 | 18.93 |

### Walk-forward (in-sample)

| Trening | Test | Odabrana | Odabrana exp. (R) | n | Osnovna exp. (R) | n |
|---|---|---|---|---|---|---|
| 2021 | 2022 | OSNOVNA (spec) | -0.08 | 280 | -0.08 | 280 |
| 2021+2022 | 2023 | c1_no_breakeven | -0.15 | 132 | -0.15 | 133 |

Osnovna po godinama:

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| 2021 | 223 | 0.02 | 1.06 | 38.57 | 2.44 | 0.17 | 0.13 | 334.68 | 5.03 |
| 2022 | 280 | -0.08 | 0.78 | 32.50 | 6.15 | -0.97 | -0.66 | 398.02 | 0.57 |
| 2023 | 133 | -0.15 | 0.57 | 29.32 | 4.58 | -1.03 | -1.01 | 220.44 | 1.64 |

### Osjetljivost (samo informacija)

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| c1_setup_max_bars_6 | 786 | -0.06 | 0.88 | 33.08 | 11.74 | -1.06 | -0.46 | 1 157.81 | 18.28 |
| c1_setup_max_bars_10 | 818 | -0.07 | 0.86 | 33.13 | 12.57 | -1.16 | -0.54 | 1 075.77 | 17.94 |
| c1_chandelier_1.5 | 816 | -0.06 | 0.85 | 32.72 | 11.62 | -1.18 | -0.59 | 1 177.69 | 7.91 |
| c1_chandelier_2.5 | 798 | -0.06 | 0.88 | 35.09 | 11.70 | -1.12 | -0.46 | 1 114.53 | 19.70 |

Testiranih konfiguracija na in-sample dijelu: 8.

![C1](equity_c1.png)

## C2

### OOS (zamrznuta osnovna postavka)

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OOS | 85 | -0.17 | 0.65 | 41.18 | 3.65 | -1.00 | -0.91 | 155.69 | -0.74 |

Monte Carlo (OOS tradeovi, s ponavljanjem): max DD p50 3.64 %, p95 6.03 %, kill switch 0 % simulacija. 10. 10. 2025.: -0.23 %.

Po simbolu: BTCUSDT n=19 exp -0.107R, ETHUSDT n=66 exp -0.189R

### Koliko je signala uklonio svaki filtar

- In-sample, filtri signala (redom): `{"setups": 13759, "removed_incomplete_vwap": 17, "removed_time_window": 1996, "removed_regime": 8544, "removed_trend_day": 50, "signals": 3152}`
- In-sample, filtri prije ulaza (troškovi, R:R, funding, risk limiti): `{"signals": 3152, "cost_filter": 1184, "entered": 222, "rr_filter": 261, "funding_filter": 26, "loss_streak_pause": 27, "symbol_owned": 22, "outside_period": 1410}`
- OOS, filtri signala: `{"setups": 13759, "removed_incomplete_vwap": 17, "removed_time_window": 1996, "removed_regime": 8544, "removed_trend_day": 50, "signals": 3152}`
- OOS, filtri prije ulaza: `{"signals": 3152, "outside_period": 1742, "cost_filter": 1176, "rr_filter": 132, "entered": 85, "symbol_owned": 10, "funding_filter": 2, "loss_streak_pause": 5}`

### In-sample 2020–2023: osnovna + varijante iz tablice

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OSNOVNA (spec) | 222 | -0.17 | 0.69 | 40.99 | 8.72 | -1.09 | -0.83 | 365.87 | -3.35 |
| c2_limit_at_2sigma | 472 | -0.13 | 0.77 | 35.38 | 11.68 | -1.55 | -0.87 | 567.92 | -0.17 |
| c2_half_exit | 225 | -0.12 | 0.74 | 43.11 | 7.08 | -0.81 | -0.70 | 359.67 | -1.89 |
| c2_no_breakeven | 218 | -0.17 | 0.71 | 37.16 | 9.03 | -1.08 | -0.83 | 360.19 | -3.41 |

### Walk-forward (in-sample)

| Trening | Test | Odabrana | Odabrana exp. (R) | n | Osnovna exp. (R) | n |
|---|---|---|---|---|---|---|
| 2021 | 2022 | c2_limit_at_2sigma | 0.00 | 102 | -0.07 | 55 |
| 2021+2022 | 2023 | c2_limit_at_2sigma | -0.29 | 58 | -0.16 | 18 |

Osnovna po godinama:

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| 2021 | 115 | -0.24 | 0.62 | 38.26 | 5.88 | -0.94 | -0.95 | 190.60 | -2.24 |
| 2022 | 55 | -0.07 | 0.85 | 45.45 | 2.14 | -0.16 | -0.19 | 95.50 | -0.35 |
| 2023 | 18 | -0.16 | 0.58 | 33.33 | 0.96 | -0.14 | -0.38 | 33.05 | -1.02 |

### Osjetljivost (samo informacija)

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| c2_band_1.8 | 235 | -0.23 | 0.58 | 35.74 | 10.58 | -1.45 | -1.17 | 329.56 | -3.86 |
| c2_band_2.2 | 160 | -0.12 | 0.77 | 43.75 | 7.31 | -0.57 | -0.50 | 273.77 | -2.27 |
| c2_time_stop_6 | 229 | -0.15 | 0.70 | 40.61 | 8.77 | -1.02 | -0.82 | 377.87 | -3.68 |
| c2_time_stop_10 | 228 | -0.14 | 0.75 | 42.11 | 8.50 | -0.92 | -0.69 | 374.69 | -3.61 |

Testiranih konfiguracija na in-sample dijelu: 8.

![C2](equity_c2.png)

## Tumačenje

- C je najosjetljivija na troškove (spec 8.3). Na 15m okviru stop od oko 1 ATR iznosi samo 0,2–0,6 % cijene, pa fee i slippage pojedu velik dio 1R. Troškovni filtar (≤ 20 % 1R) zato odbacuje velik dio signala, a oni koji prođu i dalje nemaju dovoljnu bruto prednost.
- Varijante s post-only limit ulazom smanjuju trošak ulaza, ali uvode adverse selection: limit se izvrši najčešće baš kad cijena nastavlja protiv nas.
- Rezultat se slaže s istraživanjem v2.1–v2.3 u ovom repozitoriju: intraday i scalping pravila na BTC i ETH nisu imala prednost nakon troškova.
- **Model.** 1m svijeće služe za VWAP i za zatvaranje u 23:55. Stopovi se okidaju po 15m mark price svijećama, a ako su stop i cilj u istoj svijeći, uzima se stop. Limit nalog se izvršava tek kad cijena prođe kroz razinu. Fee: taker 0,05 % i maker 0,02 %, slippage 2 bps, na stopu dvostruko. Funding se obračunava iz povijesti.
