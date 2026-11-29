# Strategija C – VWAP 15m (C1 i C2): backtest i validacija

*Generirano 2026-11-29T01:15:44+00:00 iz `mxbot backtest --strategy C`. Brojevi nisu ručno upisani.*

## Presuda

- **C1: NE PROLAZI** – expectancy -0.075R nije > 0; profit factor 0.81 < 1.3
- **C2: NE PROLAZI** – premalo tradeova (85 < 100); expectancy -0.170R nije > 0; profit factor 0.65 < 1.3

Kriteriji (OOS 2024 → danas, nakon svih troškova, rizik 0,2 %): expectancy > 0, PF ≥ 1,3, max DD ≤ 10 %, ≥ 100 tradeova; C1 i C2 se ocjenjuju odvojeno. Strategija koja ne prođe ostaje `enabled: false`.

## C1

### OOS (zamrznuta osnovna postavka)

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OOS | 475 | -0.08 | 0.81 | 33.26 | 7.22 | -2.46 | -0.95 | 755.57 | 7.82 |

Monte Carlo (OOS tradeovi, s ponavljanjem): max DD p50 8.61 %, p95 11.91 %, kill switch 0 % simulacija. 10. 10. 2025.: 0.00 %.

Po simbolu: BTCUSDT n=160 exp -0.059R, ETHUSDT n=315 exp -0.083R

### Koliko je signala uklonio svaki filtar

- Filtri signala, redom, na cijeloj povijesti 2020 → danas (prije podjele na razdoblja): `{"setups": 38830, "removed_incomplete_vwap": 73, "removed_time_window": 5718, "removed_regime": 25652, "removed_weekly_vwap": 1545, "signals": 5842}`
- In-sample, filtri prije ulaza (troškovi, R:R, funding, risk limiti; `outside_period` = signal izvan razdoblja): `{"signals": 5842, "cost_filter": 1909, "funding_filter": 304, "entered": 780, "symbol_owned": 198, "loss_streak_pause": 218, "max_entries_per_day": 9, "outside_period": 2424}`
- OOS, filtri prije ulaza: `{"signals": 5842, "outside_period": 3418, "entered": 475, "cost_filter": 1615, "symbol_owned": 144, "loss_streak_pause": 168, "funding_filter": 18, "max_entries_per_day": 4}`

### In-sample 2020–2023: osnovna + varijante iz tablice

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OSNOVNA (spec) | 780 | -0.03 | 0.92 | 35.13 | 10.00 | -0.72 | -0.31 | 1 209.37 | 19.20 |
| c1_limit_at_vwap | 690 | -0.03 | 0.93 | 29.57 | 7.91 | -0.66 | -0.23 | 1 135.42 | 15.91 |
| c1_breakeven_1.5r | 773 | -0.03 | 0.93 | 33.64 | 9.41 | -0.65 | -0.27 | 1 205.58 | 19.06 |
| c1_no_breakeven | 770 | -0.03 | 0.92 | 33.51 | 9.62 | -0.68 | -0.29 | 1 200.31 | 19.11 |

### Walk-forward (in-sample)

| Trening | Test | Odabrana | Odabrana exp. (R) | n | Osnovna exp. (R) | n |
|---|---|---|---|---|---|---|
| 2021 | 2022 | c1_breakeven_1.5r | -0.07 | 274 | -0.08 | 272 |
| 2021+2022 | 2023 | c1_breakeven_1.5r | -0.14 | 128 | -0.14 | 129 |

Osnovna po godinama:

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| 2021 | 216 | 0.08 | 1.20 | 41.67 | 2.14 | 0.55 | 0.38 | 330.65 | 6.61 |
| 2022 | 272 | -0.08 | 0.79 | 33.82 | 6.30 | -0.91 | -0.59 | 387.81 | 0.31 |
| 2023 | 129 | -0.14 | 0.60 | 30.23 | 4.23 | -0.93 | -0.93 | 215.26 | 1.84 |

### Osjetljivost (samo informacija)

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| c1_setup_max_bars_6 | 737 | -0.03 | 0.92 | 34.60 | 10.12 | -0.67 | -0.29 | 1 159.02 | 18.19 |
| c1_setup_max_bars_10 | 800 | -0.05 | 0.89 | 33.62 | 11.77 | -0.98 | -0.44 | 1 138.64 | 17.65 |
| c1_chandelier_1.5 | 804 | -0.07 | 0.82 | 32.96 | 11.07 | -1.39 | -0.69 | 1 166.97 | 8.66 |
| c1_chandelier_2.5 | 767 | -0.06 | 0.87 | 35.33 | 11.28 | -1.14 | -0.46 | 1 087.15 | 19.74 |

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

- Filtri signala, redom, na cijeloj povijesti 2020 → danas (prije podjele na razdoblja): `{"setups": 13759, "removed_incomplete_vwap": 17, "removed_time_window": 1996, "removed_regime": 8544, "removed_trend_day": 50, "signals": 3152}`
- In-sample, filtri prije ulaza (troškovi, R:R, funding, risk limiti; `outside_period` = signal izvan razdoblja): `{"signals": 3152, "cost_filter": 1184, "entered": 222, "rr_filter": 261, "funding_filter": 26, "loss_streak_pause": 27, "symbol_owned": 22, "outside_period": 1410}`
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
