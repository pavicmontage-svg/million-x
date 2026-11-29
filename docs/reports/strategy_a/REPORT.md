# Strategija A – trend-following 4h: backtest i validacija

*Generirano 2026-11-29T01:11:22+00:00 iz `mxbot backtest --strategy A`. Brojevi nisu ručno upisani.*

## Presuda

**PROLAZI** kriterije iz sekcije 10 na OOS dijelu (2024 → danas, nakon svih troškova, rizik 0.4 % po tradeu). Zato je u `config/settings.yaml` postavljeno `strategy_a.enabled: true` (radi samo na DEMO-u; live ostaje zaključan do Faze 7).

**Iskreno o rezultatu:**
- profit factor 1.31 je tek malo iznad praga 1,3, a prednost je mala (expectancy 0.167 R po tradeu);
- uz rizik 0,4 % po tradeu to je CAGR 3.93 % – bot neće brzo povećavati kapital;
- u 5 % Monte Carlo simulacija iste duljine rezultat je -1.83 % (gubitak je realna mogućnost);
- walk-forward unutar in-sample dijela nije pokazao da bi odabir varijante pomogao (vidi 2.), pa ostaje osnovna postavka;
- demo nije live: Binance upozorava da demo tržišni podaci nisu jednaki stvarnima (sekcija 5).

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OOS (zamrznuta osnovna) | 175 | 0.17 | 1.31 | 40.00 | 6.35 | 3.93 | 0.74 | 217.38 | 53.94 |

- Kriteriji: expectancy > 0, PF ≥ 1,3, max DD ≤ 10 %, ≥ 30 tradeova.
- Monte Carlo (bootstrap OOS tradeova s ponavljanjem, 5000 simulacija, pravila prepolovljenja i kill switcha): max DD p50 4.86 %, p95 9.11 %, kill switch u 0 % simulacija; povrat p05/p50/p95 -1.83 / 12.06 / 27.91 %.
- Ukupno testiranih konfiguracija na in-sample dijelu: **17** (osnovna + 8 varijanti iz tablice + 8 provjera osjetljivosti). Na OOS dijelu testirana je samo jedna, zamrznuta osnovna postavka.

![OOS equity](equity_oos.png)

## 1. In-sample 2020–2023 (osnovna + varijante, jedna po jedna)

Prvih 365 dana služi samo za zagrijavanje ATR percentila, pa tradeova realno ima od 2021.

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OSNOVNA (spec) | 154 | 0.19 | 1.44 | 41.56 | 5.82 | 1.66 | 0.51 | 146.65 | 80.07 |
| stop_1.5atr | 154 | 0.12 | 1.21 | 35.71 | 7.77 | 0.99 | 0.28 | 179.27 | 78.04 |
| stop_2.5atr | 153 | 0.17 | 1.45 | 41.18 | 4.13 | 1.49 | 0.54 | 118.61 | 68.97 |
| stop_3atr | 153 | 0.17 | 1.53 | 41.83 | 3.61 | 1.48 | 0.61 | 100.13 | 57.89 |
| exit_donchian10 | 137 | 0.32 | 1.66 | 36.50 | 5.04 | 2.47 | 0.62 | 131.83 | 134.01 |
| breakeven_1.5r | 152 | 0.20 | 1.45 | 39.47 | 5.86 | 1.73 | 0.54 | 146.32 | 80.10 |
| no_breakeven | 151 | 0.21 | 1.47 | 39.74 | 5.84 | 1.78 | 0.55 | 146.27 | 80.01 |
| no_time_stop | 152 | 0.17 | 1.37 | 40.79 | 6.78 | 1.45 | 0.44 | 142.35 | 80.46 |
| regime_no_adx | 246 | 0.16 | 1.37 | 41.46 | 6.26 | 2.30 | 0.57 | 256.26 | 145.95 |

![IS equity](equity_in_sample.png)

## 2. Walk-forward unutar in-sample dijela

Na godinama za trening bira se postavka s najvećim expectancyjem (osnovna ili varijanta), a zatim se provjerava na sljedećoj godini.

| Trening | Test | Odabrana | Odabrana: exp. (R) | n | Osnovna: exp. (R) | n |
|---|---|---|---|---|---|---|
| 2021 | 2022 | regime_no_adx | 0.12 | 87 | 0.16 | 55 |
| 2021+2022 | 2023 | regime_no_adx | 0.34 | 96 | 0.51 | 63 |

Osnovna postavka po godinama:

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| 2021 | 36 | -0.33 | 0.38 | 25.00 | 5.60 | -0.81 | -0.72 | 25.90 | 30.36 |
| 2022 | 55 | 0.16 | 1.35 | 43.64 | 3.78 | 0.70 | 0.28 | 44.12 | 13.47 |
| 2023 | 63 | 0.51 | 2.29 | 49.21 | 1.98 | 3.35 | 1.09 | 79.77 | 37.37 |

## 3. Osjetljivost (samo informacija, ništa od ovoga se ne bira)

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| donchian_15 | 162 | 0.20 | 1.48 | 43.21 | 6.47 | 1.89 | 0.57 | 154.34 | 86.06 |
| donchian_25 | 145 | 0.20 | 1.48 | 44.14 | 5.43 | 1.70 | 0.53 | 139.37 | 73.73 |
| volume_1.1x | 163 | 0.16 | 1.37 | 41.10 | 5.49 | 1.51 | 0.46 | 153.14 | 84.80 |
| volume_1.3x | 147 | 0.22 | 1.53 | 42.86 | 4.49 | 1.88 | 0.58 | 143.35 | 78.13 |
| chandelier_2.5 | 169 | 0.13 | 1.32 | 37.87 | 5.05 | 1.29 | 0.43 | 160.69 | 68.54 |
| chandelier_3.5 | 144 | 0.25 | 1.53 | 39.58 | 5.24 | 2.03 | 0.58 | 140.54 | 92.28 |
| atr_pct_85 | 148 | 0.22 | 1.51 | 43.24 | 5.65 | 1.86 | 0.57 | 144.87 | 81.19 |
| atr_pct_95 | 159 | 0.19 | 1.45 | 42.14 | 5.73 | 1.75 | 0.53 | 150.33 | 81.12 |

## 4. OOS detalji

Po simbolu:

| Simbol | n | Exp. (R) | PF | Win % | PnL |
|---|---|---|---|---|---|
| BTCUSDT | 63 | 0.27 | 1.53 | 49.21 | 689.01 |
| ETHUSDT | 55 | 0.19 | 1.30 | 29.09 | 416.16 |
| SOLUSDT | 57 | 0.03 | 1.07 | 40.35 | 80.19 |

Po godini ulaza:

| Godina | n | Exp. (R) | PF | Win % | PnL |
|---|---|---|---|---|---|
| 2024 | 56 | 0.23 | 1.52 | 44.64 | 514.23 |
| 2025 | 59 | 0.27 | 1.57 | 47.46 | 665.75 |
| 2026 | 60 | 0.01 | 1.00 | 28.33 | 5.38 |

Long / short:

| Smjer | n | Exp. (R) | PF | Win % | PnL |
|---|---|---|---|---|---|
| long | 89 | 0.12 | 1.22 | 38.20 | 433.55 |
| short | 86 | 0.21 | 1.40 | 41.86 | 751.81 |

Razlozi izlaza (OOS): `{"trail_stop": 120, "stop": 47, "time_stop": 7, "stop_crossed": 1}`

Distribucija R (OOS, granice −3, −1,5, −1, −0,5, 0, 0,5, 1, 2, 3, 5, 10): `[0, 51, 41, 13, 13, 7, 28, 13, 8, 1]`

Koliko je signala uklonio svaki filtar (OOS, engine): `{"A": {"signals": 773, "outside_period": 376, "entered": 175, "symbol_owned": 203, "funding_filter": 6, "correlation_limit": 9, "loss_streak_pause": 4}}`

**Ekstremni dan 10. 10. 2025.:** promjena kapitala 0.00 %, otvorenih A pozicija tog dana: 0.

Najgori dani (OOS): 2024-06-25 -1.09 %, 2025-06-23 -1.08 %, 2025-10-31 -1.06 %, 2026-01-06 -1.04 %, 2026-09-23 -0.98 %

## 5. Usporedba s istraživanjem v2.3

| v2.3 strategija | CAGR % (val.) | Max DD % | Sharpe |
|---|---|---|---|
| v2.3 Donchian 20/10 (dnevno, 10 coinova) | -32 | 86 | -0.10 |
| v2.3 Donchian 55/20 (odabrana) | -15 | 73 | 0.13 |
| v2.3 TSMOM long-only (odabrana) | 24 | 46 | 0.68 |

A na OOS-u: CAGR 3.93 %, max DD 6.35 %, Sharpe 0.74.

Razlike zbog kojih brojevi nisu izravno usporedivi:
- **Veličina pozicije.** v2.3 je držao cijeli kapital u portfelju od 10 coinova (po volatilnosti ili jednako ponderirano), zato drawdowni od 46–86 %. A riskira 0,4 % kapitala po tradeu, uz limit od 0,9 % u istom smjeru. Izloženost je mala, pa su i CAGR i drawdown mali.
- **Ulaz.** v2.3 Donchian i TSMOM ulazili su bez filtera. A traži režim (ADX i EMA50/200), volumen ≥ 1,2× prosjeka i ATR izvan gornjih 10 %.
- **Izlaz.** v2.3 izlazi na suprotnom kanalu ili na promjeni signala. A ima početni stop od 2 ATR, breakeven na +1R, 33 % na +2R, Chandelier 3×ATR(22) i time stop.
- **Okvir i simboli.** v2.3 radi na dnevnim podacima s 10 instrumenata, A na 4h s BTC, ETH i SOL.
- **Zajedničko.** Oba istraživanja pokazuju da je čisti trend-following na kriptu u 2024–2026 slabiji nego 2020–2021.

## Napomene o modelu

- **Troškovi.** Taker 0,05 % za market i stop naloge, maker 0,02 % za TP limit. Slippage je 2 bps (BTC, ETH) i 5 bps (SOL), na stopovima dvostruko. Funding se obračunava pri svakom obračunu iz povijesti.
- **Okidanje stopova.** Stopovi se okidaju po mark price svijećama, a gap kroz stop izvršava se na otvaranju svijeće. Ako su stop i cilj mogući u istoj svijeći, uzima se stop.
- **Kapital.** Početni kapital je 10 000 USDT i nema `capital_cap`, tako da se vidi compounding. Primjenjuju se svi limiti iz sekcije 6: korelacija, dnevni limit, niz gubitaka, drawdown pravila i fat-finger.
- **Što nije modelirano.** Filtar likvidnosti iz knjige naloga nema povijesnih podataka i u backtestu se smatra zadovoljenim. Funding filtar koristi zadnji obračunati funding, a ne predviđeni.
