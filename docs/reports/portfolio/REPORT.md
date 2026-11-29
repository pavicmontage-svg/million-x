# Portfelj – svi limiti zajedno i Monte Carlo

*Generirano 2026-11-29T01:10:23+00:00.* Uključene strategije: **A**.

**Kriterij (sekcija 10): 95. percentil max drawdowna iz Monte Carla < 15 % → PROLAZI** (p95 = 11.78 %).

| Postavka | Tradeova | Expectancy (R) | PF | Win % | Max DD % | CAGR % | Sharpe | Fee (USDT) | Funding (USDT) |
|---|---|---|---|---|---|---|---|---|---|
| OOS 2024 → | 175 | 0.17 | 1.31 | 40.00 | 6.35 | 3.93 | 0.74 | 217.38 | 53.94 |
| Cijelo razdoblje 2020 → | 329 | 0.18 | 1.36 | 40.73 | 6.35 | 3.30 | 0.69 | 389.97 | 140.44 |

- Monte Carlo A: bootstrap tradeova s ponavljanjem (5000 simulacija), uz pravila prepolovljenja i kill switcha. Max DD p50 5.64 %, p95 10.03 %, kill switch u 0.0 % simulacija.
- Monte Carlo B: blok-bootstrap dnevnih povrata cijelog portfelja (blokovi od 10 dana). Max DD p50 7.55 %, p95 11.78 %.
- Događaji governora (cijelo razdoblje): `{"loss_streak_pause": 40}`.

Strategija B se izvršava zasebno od A i C (delta-neutralna, ne ulazi u limit korelacije) i ima vlastiti izvještaj.

![portfelj](equity_portfolio.png)
