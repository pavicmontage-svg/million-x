# Upute: integracijski test na tvom računalu (Docker)

Ovo pokrećeš na svom računalu u Hrvatskoj. Bot se spaja **samo na Binance Demo Trading** i radi s demo sredstvima.

## 1. Jednokratna priprema

1. **Instaliraj Docker**
   - Windows ili Mac: instaliraj [Docker Desktop](https://www.docker.com/products/docker-desktop/) i pokreni ga. Kad ikona kita prestane "disati", Docker je spreman.
   - Linux: instaliraj `docker` i `docker compose` plugin iz paketa svoje distribucije.
2. **Preuzmi kod**: na GitHubu otvori `pavicmontage-svg/million-x`, granu `ccr-03b90bb5-oo0gk2`, pa *Code → Download ZIP*. Raspakiraj arhivu i uđi u mapu `bot/`. Ako koristiš git, može i `git clone` + `git checkout ccr-03b90bb5-oo0gk2`.
3. **Napravi demo API ključ**
   - Prijavi se na Binance i otvori **Demo Trading**, pa *API Management → Create API*.
   - Dozvole uključi ovako:
     - **Enable Reading**: da.
     - **Enable Futures**: da.
     - **Enable Spot & Margin Trading**: da (za spot dio testa i strategiju B).
     - **Permits Universal Transfer**: opcionalno, samo za test `--transfer`.
     - **Enable Withdrawals**: **NIKAD**.
4. **Upiši ključ**
   - U mapi `bot/` kopiraj `.env.example` u `.env`.
   - U `.env` upiši `BINANCE_DEMO_API_KEY` i `BINANCE_DEMO_API_SECRET`.
   - `.env` nikome ne šalji. Git ga ne sprema, jer je u `.gitignore`.
5. **Telegram** (opcionalno, ali preporučeno): vidi [TELEGRAM.md](TELEGRAM.md).
6. **Ugasi TIS carry bot** na demo računu i zatvori njegove pozicije. Ako na računu ostanu tuđe pozicije ili nalozi, test ih prijavi i **ne pokreće** testove naloga.

## 2. Pokretanje

Najlakše je preko skripte, koja prvo radi provjere samo za čitanje, a zatim te pita želiš li i test naloga:

- Windows (PowerShell, u mapi `bot`): `powershell -ExecutionPolicy Bypass -File .\scripts\run-integration.ps1`
- Linux ili Mac (u mapi `bot`): `./scripts/run-integration.sh`

Ručno, korak po korak:

```bash
docker compose build
docker compose run --rm mxbot config-check            # provjera postavki (ključevi se prikazuju skriveno)
docker compose run --rm mxbot preflight               # strane pozicije/nalozi? (samo čitanje)
docker compose run --rm mxbot integration-test        # sve provjere bez naloga
docker compose run --rm mxbot integration-test --orders --spot-orders --transfer   # + nalozi na DEMO
docker compose run --rm mxbot telegram-test           # probna Telegram poruka
```

Ako account još nije u one-way i single-asset načinu, dodaj `--apply-settings`. Test će ih tada sam postaviti, ali samo ako nema otvorenih pozicija.

## 3. Što test naloga radi na demo računu

1. Na BTCUSDT postavi isolated margin i polugu 3x.
2. Otvori malu long poziciju market nalogom (oko 115 USDT nominale, što je minimum burze plus 15 %).
3. Postavi stop (STOP_MARKET preko Algo API-ja, `reduceOnly`, `MARK_PRICE`) i provjeri da je potvrđen preko REST-a i preko `ALGO_UPDATE` eventa.
4. Postavi drugi stop, pa otkaže prvi. Tako se utvrdi koji postupak zamjene stopa Binance prihvaća.
5. Postavlja dodatne stopove dok Binance ne vrati -4045 (najviše 12), pa ih otkaže.
6. Pošalje stop koji bi se odmah okinuo i očekuje grešku -2021.
7. Zatvori poziciju `reduceOnly` market nalogom, s količinom pročitanom s burze, i provjeri što se dogodilo sa stopom.
8. Otkaže sve naloge na BTCUSDT i pošalje `reduceOnly` nalog bez pozicije, uz očekivanu grešku -2022.
9. Kupi pa proda malu količinu spot BTC-a (oko 8 USDT) i pritom provjeri spot user data preko WebSocket API-ja.
10. Prebaci 1 USDT spot → futures → spot (provjera radi li transfer u demo načinu).

Na kraju **uvijek** slijedi čišćenje: otkazuju se svi nalozi na BTCUSDT, a eventualna preostala pozicija zatvara se. Ako čišćenje ne uspije, izvještaj to jasno označi (FAIL) i tada provjeri demo račun ručno.

## 4. Rezultat

Izvještaj se sprema u `bot/data/reports/integration-<datum>.md` (čitljiv) i `.json` (detaljan). Ako je Telegram postavljen, stiže i kratki sažetak.

**Pošalji mi obje datoteke**, na primjer tako da ih zalijepiš u chat. U njima nema ključeva. Iz njih utvrđujem što se u demo okruženju razlikuje od dokumentacije: routed WebSocket putanje, -4045 limit, postupak zamjene stopa i radi li transfer.

## 5. Pokretanje bota: paper tjedan, zatim demo (Faza 6)

Uključena je samo strategija A, jer je jedina prošla validaciju (izvještaji su u `docs/reports/`).

**1. Paper, 1 tjedan.** Signali i simulirana izvršenja idu na stvarnim (live) tržišnim podacima. Nalozi se ne šalju i ključ nije potreban.
```bash
docker compose --profile paper up -d paper
docker compose run --rm mxbot status            # stanje, pozicije, stopovi, limiti
docker compose logs -f paper                    # log uživo
```

**2. Demo, najmanje 4 tjedna.** Bot trguje na Binance Demo Tradingu, a vanjski watchdog šalje upozorenje ako bot utihne na više od 10 minuta.
```bash
docker compose --profile paper down             # zaustavi paper
docker compose --profile bot up -d bot watchdog
```

**Upravljanje botom**
- Zaustavljanje: `docker compose --profile bot stop bot`. Otvorene pozicije ostaju zaštićene stopovima na burzi.
- Kill switch: `docker compose run --rm mxbot kill`. Otkazuje sve naloge, zatvara sve pozicije i zaustavlja bota.
- Nakon kill switcha: `docker compose run --rm mxbot restart --reset-peak`, pa ponovno `up -d bot`. Bot kreće s pola rizika dok kapital ne naraste 5 %.
- Uplata ili isplata: `docker compose run --rm mxbot cashflow -- -500 --note "isplata"`. Ne računa se kao dobit ni gubitak.
- Pri svakom pokretanju bot provjerava ima li na računu tuđih pozicija i naloga. Ako ih ima, ne trguje i šalje upozorenje.
- U 00:05 UTC stiže dnevni izvještaj na Telegram (PnL, otvorene pozicije i rizik, fee, funding, usporedba s backtestom).

## 6. Česti problemi

| Poruka | Značenje |
|---|---|
| `HTTP 451 ... restricted location` | Binance s te lokacije ne dopušta pristup. Ne zaobilazi to (VPN i slično) – javi mi. |
| `-2015 Invalid API-key, IP, or permissions` | Ključ nije demo ključ, nema potrebne dozvole ili ima IP ograničenje. |
| `-1021 Timestamp ...` | Sat računala kasni. Uključi automatsko podešavanje vremena. |
| `Bot ili drugi test već radi` | Neki drugi `mxbot` proces drži lock. Pričekaj da završi. |
| Strane pozicije/nalozi | Zatvori ih ručno na demo računu (npr. TIS carry), pa ponovi test. |
