# MILLION-X bot (`mxbot`)

Novi bot prema [`docs/BOT_SPEC.md`](../docs/BOT_SPEC.md). Stari `backend/` ostaje netaknut.
Isti Python kod (`src/mxbot`) radi u Dockeru na računalu i u Android aplikaciji (`../android-bot`).

## Stanje (Faza 1 – temelji)

| Dio | Stanje |
|---|---|
| Config (`config/settings.yaml`, pydantic shema, tvrde granice) | gotovo |
| Binance adapter: futures + spot REST, Algo Order API, routed WebSocket, spot WS API user data | gotovo, testirano na lažnoj burzi; na pravom demo računu provjerava ga integracijski test |
| Provjera stranih pozicija i naloga pri pokretanju | gotovo |
| SQLite (nalozi, vlasništvo pozicija, audit), lock jedne instance, JSON logovi bez tajni | gotovo |
| Telegram obavijesti | gotovo ([upute](docs/TELEGRAM.md)) |
| Povijesni podaci s data.binance.vision (parquet; na Androidu .npz) | gotovo |
| Demo integracijski test + Docker | gotovo ([upute](docs/UPUTE_DOCKER.md)) |
| Backtest, risk modul, strategije, izvršenje uživo | Faze 2–6 |

## Naredbe

```
mxbot config-check | download-data | preflight | integration-test | telegram-test
mxbot backtest | paper | demo | status | kill | restart --reset-peak | cashflow   # kasnije faze
mxbot live                                                                     # zaključano do Faze 7
```

Primjer: `mxbot download-data --preset a-c` preuzima BTC, ETH i SOL perp podatke (4h, 15m i 1m klineove, mark price i funding od 2020.) te sprema izvještaj o rupama u `data/reports/`.

## Razvoj

```bash
pip install -e ".[data,yaml,dev]"
pytest                      # svi testovi (oznaka `network` = test sa stvarnom arhivom data.binance.vision)
```

CI (`.github/workflows/mxbot.yml`) testove pokreće dvaput:
- s najnovijim paketima;
- s točno onim verzijama koje Android aplikacija dobije od Chaquopyja (`requirements-android.txt`: pydantic 1.10, numpy 1.26, pandas 2.1, bez pyarrow i PyYAML).

Nakon toga gradi APK.

## Struktura

```
src/mxbot/
  config/        schema.py (sve zadane vrijednosti iz specifikacije), loader.py (YAML/JSON + .env)
  exchange/      base.py (sučelje neovisno o burzi), errors.py, filters.py, ids.py
    binance/     http.py (potpis, vrijeme, limiti), futures.py, spot.py, ws.py, parse.py
  data/          vision.py (data.binance.vision), store.py (parquet / npz)
  runtime/       lock.py, clock.py, preflight.py (strane pozicije/nalozi)
  storage/       db.py (SQLite + migracije)
  monitoring/    logs.py (JSON + redakcija tajni), notify.py (Telegram)
  integration/   demo_suite.py, report.py
  android_entry.py  most prema Android aplikaciji
```
