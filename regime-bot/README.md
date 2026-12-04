# MILLION-X · Regime Bot

Bot za Binance USDⓈ-M futures koji radi po istoj mehanici koju The Crypto Gods javno pokazuju na stranici svog bota:

| Njihov bot (opis sa stranice) | Ovdje |
|---|---|
| BTC regime switch, "Bear shorts armed" | BTC u odnosu na baznu liniju (30-dnevni prosjek). ≤ −7 % → BEAR (samo shortovi), iznad linije → BULL (samo breakout longovi), između → čeka |
| Directional shorts + breakout longs | Proboj 48-satnog maksimuma/minimuma + momentum filter |
| Momentum / Stretch na radaru | Momentum u σ, Stretch = udaljenost od EMA50 u ATR-ovima (ne juri preispružene) |
| Passive Liquidity Capture | Post-only (maker) ulaz na najboljoj cijeni, do 3 pokušaja, pa opcionalno taker s granicom cijene |
| Funding-Aware Risk Filtering | Ne ulazi kad bi plaćao previsok funding (gužva na toj strani) |
| Volatility-adaptive risk shields | ATR stop, nikad uži od 0,8 % ni širi od 6 % |
| Dynamic Trailing Defense | Breakeven na +1R, ATR trailing od +1,5R |
| Profit lock 25–90 % (zadano 65 %), Gentle / Tight / Halfway / Custom | Isto, gumbima na dashboardu; stop se samo steže |
| Up to $15, 4 slota | `max_notional_usd = 15`, `max_positions = 4` |
| Exchange stops armed | Stop je pravi STOP_MARKET nalog na Binanceu (Algo Order API) — štiti i kad bot ne radi. Kod njih je "Move Locks Tighter" samo lokalni stop |
| Lozinka za live, canary | `set-passcode` + `--arm-live`, prvih 5 live tradeova minimalne veličine |
| Walk-forward backtest, 3 faze | `python run.py backtest --optimize` |

Njihov kod nije javan (radi na njihovom serveru), pa ovo nije kopija koda nego vlastita implementacija istih pravila. Brojke s njihove stranice (+106,5 %, PF itd.) su backtest bez ijednog live tradea — ne vjeruj im, pusti vlastiti backtest na stvarnim podacima.

## Što ti treba
- Python 3.11 ili noviji. Nikakvi dodatni paketi (`pip install` nije potreban).
- Za demo/live: Binance API ključ s uključenim Futures pravom, račun u **One-way** modu.

## Pokretanje, redom

```bash
cp config.example.toml config.toml      # Windows: copy config.example.toml config.toml

python run.py backtest --months 12               # 1) provjeri strategiju na stvarnim podacima
python run.py backtest --months 12 --optimize    #    + walk-forward (izvan uzorka)
python run.py run --mode paper                   # 2) simulacija uživo, bez ključeva
python run.py check --mode demo                  # 3) provjera demo ključeva i coinova
python run.py run --mode demo                    # 4) Binance demo račun
```

Izvještaj backtesta: `backtest_out/report.html`. Dashboard: bot u konzoli ispiše link oblika `http://127.0.0.1:8787/?t=...` — otvori točno taj link.

### API ključevi (ne stavljaj ih u config)
Windows (PowerShell):
```powershell
$env:BINANCE_API_KEY="..."; $env:BINANCE_API_SECRET="..."
```
Linux / macOS:
```bash
export BINANCE_API_KEY=... BINANCE_API_SECRET=...
```
Za demo koristi ključeve iz Binance **Demo Trading** (bot ide na `demo-fapi.binance.com`). Za live pravi ključ, **bez** prava za isplatu (withdraw), po mogućnosti s IP whitelistom.

### Telegram (opcionalno)
U configu `[telegram] enabled = true`, pa postavi `TELEGRAM_BOT_TOKEN` i `TELEGRAM_CHAT_ID`. Dobivaš poruke o ulazima, izlazima, promjeni režima i greškama.

### Dashboard s mobitela
`[dashboard] host = "0.0.0.0"`, pa na mobitelu (ista Wi-Fi mreža) otvori isti link, ali s IP adresom računala umjesto 127.0.0.1. Bez tokena u linku stranica ne radi.

### Live (pravi novac)
```bash
python run.py set-passcode
python run.py run --mode live --arm-live
```
Tek nakon što demo radi tjednima i backtest ima smisla. Prvih 5 tradeova ide minimalnom veličinom.

## Važno znati
- **BTC i ETH na Binanceu traže veći minimalni nalog** nego 15 USDT (`python run.py check` ispiše točne iznose). Uz zadane postavke ta dva coina se samo prate za režim, ne trguju. Ako ih želiš trgovati, povećaj `max_notional_usd` (npr. 100) i `risk_per_trade_usd` (npr. 1.0).
- HYPE i drugi coinovi koji nisu na Binance futuresu automatski se izbacuju uz poruku.
- Bot ulazi samo na zatvaranju svijeće (svaki sat). Ako ga pokreneš usred sata, čeka sljedeću.
- Ne dira tvoje ručne pozicije ni ručne naloge.
- `Ctrl+C` gasi bota; na demo/live stopovi ostaju na burzi.
- Dnevni limit gubitka (`max_daily_loss_usd`) zaustavlja nove ulaze do ponoći po UTC-u.
- Hitno zatvaranje svega: gumb na dashboardu ili `python run.py flatten --mode demo`.
- Stanje, dnevnik i tradeovi: `state/<mod>/` (`bot.log`, `trades.csv`).

## Testovi
```bash
python -m unittest discover tests      # ili: python -m pytest tests
```
Pokrivaju indikatore, strategiju, potpis prema Binance primjeru iz dokumentacije, cijeli tok naloga na simuliranoj burzi (djelomična punjenja, stop na burzi, lock koji se samo steže, restart s nestalim stopom) i backtest bez curenja budućih podataka.

## Struktura
```
run.py                     naredbe (check, run, backtest, set-passcode, flatten)
config.example.toml        sve postavke s objašnjenjima
regime_bot/strategy.py     pravila strategije (zajednička za live i backtest)
regime_bot/engine.py       glavna petlja, ulazi, obrana pozicija
regime_bot/brokers.py      paper simulacija i Binance izvršenje
regime_bot/binance_client.py  REST klijent (samo standardna biblioteka)
regime_bot/backtest.py     backtest i walk-forward
regime_bot/dashboard.*     lokalni dashboard
```

Ovo nije financijski savjet. Trgovanje futuresima s polugom može izgubiti cijeli uloženi iznos.
