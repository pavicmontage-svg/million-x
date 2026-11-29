# Usporedba strategija A, B i C

*Generirano 2026-11-29T02:03:05+00:00 iz izvještaja pojedinih strategija. Svi brojevi su OOS (2024 → danas), nakon svih troškova, sa zadanim rizikom iz specifikacije.*

**Najuspješnija: A – trend 4h.** Prolaze kriterije iz sekcije 10: A – trend 4h.

| Strategija | Prolazi | Tradeova | Expectancy (R) | PF | Max DD % | Godišnje % | Postotak od | Zašto ne prolazi |
|---|---|---|---|---|---|---|---|---|
| A – trend 4h | DA | 175 | 0.17 | 1.31 | 6.35 | 3.93 | cijeli kapital (rizik 0,4 %/trade) |  |
| B – funding/basis | ne | 55 | – | – | 25.04 | -4.11 | kapital za B (30 % ukupnog) | neto prinos -349.29 USDT nije pozitivan; max DD 25.04 % kapitala za B > 5 % |
| C2 – VWAP 15m | ne | 85 | -0.17 | 0.65 | 3.65 | -1.00 | cijeli kapital (rizik 0,2 %/trade) | premalo tradeova (85 < 100); expectancy -0.170R nije > 0; profit factor 0.65 < 1.3 |
| C1 – VWAP 15m | ne | 475 | -0.08 | 0.81 | 7.22 | -2.46 | cijeli kapital (rizik 0,2 %/trade) | expectancy -0.075R nije > 0; profit factor 0.81 < 1.3 |

## Kako čitati

- Rang je sljedeći: prvo strategije koje prolaze kriterije, zatim one s boljim omjerom godišnjeg povrata i max drawdowna.
- A i C mjere rezultat u R (1R = početni rizik tradea) na cijelom kapitalu bota. B nema stop u istom smislu (delta-neutralna je), pa je prikazana kao povrat i drawdown kapitala namijenjenog B (30 %). Na ukupni kapital B donosi oko 3,3 puta manje.
- Godišnji povrati su mali, jer je rizik namjerno mali: A riskira 0,4 % po tradeu, uz limit od 0,9 % u istom smjeru.
- Pojedinosti, varijante, walk-forward, Monte Carlo i ekstremni dani su u izvještajima: [A](strategy_a/REPORT.md), [B](strategy_b/REPORT.md), [C](strategy_c/REPORT.md), [portfelj](portfolio/REPORT.md).
