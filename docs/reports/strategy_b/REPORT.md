# Strategija B – funding/basis arbitraža: backtest

*Generirano 2026-11-29T02:01:47+00:00 iz `mxbot backtest --strategy B`. Brojevi nisu ručno upisani.*

## Presuda

**NE PROLAZI** kriterije (OOS 2024-01 → 2026-10: pozitivan neto prinos nakon troškova i max DD ≤ 5 % kapitala namijenjenog B). Razlozi: neto prinos -349.29 USDT nije pozitivan; max DD 25.04 % kapitala za B > 5 %.

| Razdoblje | Tradeova | Neto PnL | Funding | Basis | Fee | Povrat na kapital B % | Godišnje % | Max DD % (B) | Win % | Prosj. sati |
|---|---|---|---|---|---|---|---|---|---|---|
| OOS | 55 | -349.29 | 446.68 | -670.44 | 125.52 | -11.64 | -4.11 | 25.04 | 61.82 | 293.18 |
| In-sample | 121 | 1 362.51 | 1 743.09 | -96.68 | 283.90 | 45.42 | 11.35 | 3.95 | 67.77 | 384.51 |

Kapital namijenjen B je 30 % od 10 000 USDT, odnosno 3 000 USDT, što je maksimalna nominala spot noge (spec 6). Postoci se računaju na taj iznos. Na ukupni kapital bota prinos je 3,3 puta manji.

![B](equity_b.png)

## Koliko često uvjeti prolaze

- Trošak cijelog kruga (obje noge, ulaz i izlaz, fee i slippage): 0.500 % nominale. Test troškova zato traži prosjek fundinga u 72 h od najmanje **39.1 % godišnje**, a ne samo predfiltar od 25 %.
- Univerzum point-in-time: 464 USDT perpova sa spot parom (uključeni i kasnije delistani). Podatke ima 464, a 1h cijene preuzete su za 3519 simbol-mjeseci.
- OOS: od 1603322 provjera (svaki obračun fundinga za svaki simbol) rezultat filtera je `{"universe_perp_volume": 1208712, "prefilter_funding": 197959, "universe_listing_age": 76504, "universe_spot_volume": 23286, "entered": 55, "total_limit": 10585, "no_volume_data": 30618, "delisting_announced": 46732, "cost_test": 5209, "perp_discount": 10}`.
- In-sample filtri: `{"no_volume_data": 2319, "universe_listing_age": 44425, "prefilter_funding": 133218, "universe_perp_volume": 280401, "cost_test": 5716, "entered": 121, "total_limit": 17122, "perp_discount": 91, "delisting_announced": 4966, "universe_spot_volume": 20979, "no_hourly_data": 6}`.

Razlozi izlaza OOS: `{"protective_stop": 35, "funding_low": 18, "delisting": 1, "end_of_period": 1}`; in-sample: `{"funding_low": 39, "protective_stop": 78, "end_of_period": 4}`.

## Po godinama

OOS:

| Godina | n | Funding | Basis | Fee | PnL |
|---|---|---|---|---|---|
| 2024 | 26 | 322.31 | -57.17 | 58.35 | 206.79 |
| 2025 | 9 | 41.72 | 95.91 | 19.59 | 118.04 |
| 2026 | 20 | 82.65 | -709.18 | 47.58 | -674.11 |

In-sample:

| Godina | n | Funding | Basis | Fee | PnL |
|---|---|---|---|---|---|
| 2020 | 29 | 546.59 | -35.42 | 68.25 | 442.92 |
| 2021 | 75 | 1 072.67 | -2.55 | 174.69 | 895.43 |
| 2022 | 1 | 0.02 | -1.67 | 2.07 | -3.72 |
| 2023 | 16 | 123.81 | -57.04 | 38.89 | 27.88 |

## Najveći doprinosi po simbolu (OOS)

| Simbol | n | PnL | Funding | Basis |
|---|---|---|---|---|
| HFTUSDT | 3 | -557.18 | 39.85 | -589.67 |
| EPICUSDT | 1 | -236.19 | 5.44 | -239.89 |
| ALPINEUSDT | 4 | 178.10 | 27.41 | 160.24 |
| TUTUSDT | 3 | -166.20 | 3.67 | -164.35 |
| BANANAS31USDT | 3 | 83.74 | 14.36 | 75.60 |
| LOKAUSDT | 1 | -81.88 | 2.22 | -81.54 |
| 币安人生USDT | 4 | 81.29 | 9.19 | 81.80 |
| TRBUSDT | 2 | 79.09 | 81.11 | 2.31 |
| GUSDT | 1 | 78.80 | 1.38 | 80.14 |
| 1MBABYDOGEUSDT | 1 | 52.93 | 8.02 | 47.60 |
| BONDUSDT | 1 | 42.43 | 44.64 | 0.43 |
| DEXEUSDT | 4 | 39.83 | 9.89 | 40.01 |
| OMUSDT | 1 | -30.83 | 5.81 | -34.03 |
| ACEUSDT | 1 | 28.59 | 29.69 | 0.17 |
| ASTRUSDT | 1 | 27.66 | 1.05 | 29.28 |

## Osjetljivost (in-sample, samo informacija)

| Postavka | n | Neto PnL | Max DD % (B) |
|---|---|---|---|
| entry_avg72_20 | 121 | 1 362.51 | 3.95 |
| entry_avg72_30 | 121 | 1 362.51 | 3.95 |
| decay_0.4 | 107 | 1 490.18 | 2.02 |
| decay_0.6 | 139 | 1 228.92 | 2.93 |

## Model i ograničenja (iskreno)

- **Ulaz, izlaz i stop.** Ulaz i izlaz su na otvaranju 1h svijeće nakon obračuna fundinga. Fee je 0,1 % na spot i 0,05 % taker na perp, uz slippage od 5 bps po nozi na oba kraja. Ulaz u 5 dijelova modeliran je kao jedno izvršenje sa slippageom. Zaštitni stop je 20 % iznad ulaza, okida se po mark cijeni s dvostrukim slippageom, a spot noga se prodaje sat kasnije.
- **Što nije modelirano.** Kretanje margina na +10 % ne mijenja PnL. ADL nema povijesnih podataka. Oznake monitoringa ne mogu se rekonstruirati unatrag. Najava delistinga (perpa ili spota, što prije) aproksimirana je s 7 dana prije zadnjeg dana trgovanja. Od tada nema novih ulaza, a otvorena pozicija se zatvara (bez ranijeg blokiranja, dakle bez gledanja u budućnost).
- **Isključeni simboli.** Isključeni su 1000×-perpovi (npr. 1000PEPEUSDT), jer bi noge trebale omjer 1000:1. Često su to memecoini s visokim fundingom, pa je to vjerojatno konzervativno.
- **Razdoblje.** Funding arhive su mjesečne, pa backtest završava 31. 10. 2026.
- **v2.3.** Ranije istraživanje (v2.3) procijenilo je funding carry na oko 4 % godišnje uz vrlo mali drawdown. Ovdje je riječ o drugoj, strožoj izvedbi: spot + perp, test troškova i univerzum point-in-time.
