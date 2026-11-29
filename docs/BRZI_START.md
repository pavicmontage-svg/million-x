# MILLION-X – brzi start: kako isprobati bota

Trguje samo **strategija A** (trend-following na 4h; BTC, ETH, SOL), jer je jedina prošla validaciju. Rezultate vidi u `docs/reports/COMPARISON.md`. Live je zaključan, pa je dostupan samo **paper** (bez naloga) ili **Binance DEMO** (demo sredstva).

## A) Na mobitelu (Android aplikacija)

1. **Instalacija**
   - Na mobitelu otvori *GitHub → pavicmontage-svg/million-x → Releases*.
   - Uzmi najnoviji **MILLION-X Bot Android #N** i preuzmi `MillionX-Bot.apk`.
   - Otvori datoteku i dopusti instalaciju iz tog izvora. Pri pokretanju dopusti obavijesti.
2. **Provjera** – kartica *Status* → **Provjeri okruženje**. Sve stavke trebaju biti `True` / OK.
3. **Paper (odmah, bez ključa)** – kartica *Bot* → **Paper** → **Pokreni**.
   - Pod *Što bot prati* vidiš za BTC, ETH i SOL režim tržišta, koliko je cijena daleko od proboja i kad je sljedeće 4h zatvaranje.
   - Pod *Zadnji signali* vidiš što je bot htio otvoriti i zašto jest ili nije.
4. **Demo (pravi nalozi s demo sredstvima)**
   1. Na Binanceu otvori *Demo Trading → API Management* i napravi ključ. Uključi Reading i Futures, a **nikad** Withdrawals.
   2. Upiši ga u aplikaciju: *Postavke* → API key / secret → **Spremi**.
   3. Pokreni *Testovi* → **Pokreni test** (samo čitanje). Zatim pokreni s kvačicom *Test futures naloga* i potvrdi upisom `DEMO`.
   4. Pokreni *Bot* → **Demo** → **Pokreni**.
5. **Telegram obavijesti (preporučeno)** – *Postavke → Telegram* (upute u `bot/docs/TELEGRAM.md`).
6. **Zaustavljanje i kill switch**
   - **Zaustavi** gasi bota, a pozicije ostaju zaštićene stopovima na burzi.
   - **KILL** otkazuje sve naloge i zatvara sve pozicije.

Za rad 24/7 isključi optimizaciju baterije za aplikaciju (*Postavke → Aplikacije → MILLION-X Bot → Baterija → Bez ograničenja*).

## B) Na računalu (Docker) – pouzdanije za dugotrajan demo

Upute su u `bot/docs/UPUTE_DOCKER.md`. Ukratko:
```bash
cd bot
cp .env.example .env              # upiši demo ključ (i Telegram)
./scripts/run-integration.sh      # Windows: .\scripts\run-integration.ps1
docker compose --profile paper up -d paper          # paper tjedan
docker compose --profile bot up -d bot watchdog     # demo 4+ tjedna
docker compose run --rm mxbot status
```

## Što očekivati

- **Učestalost.** U backtestu (2024–2026) A je otvarala oko 1 trade tjedno na sva tri simbola. Signal se provjerava samo pri zatvaranju 4h svijeće (00, 04, 08, 12, 16, 20 UTC), pa je normalno da danima nema ulaza.
- **Rizik.** Rizik po tradeu je 0,4 % od min(kapital, 5000 USDT), dakle najviše 20 USDT po tradeu. Stop je oko 2 ATR. Na +1R stop ide na breakeven, na +2R zatvara se 33 % pozicije, a ostatak prati trailing stop.
- **Očekivani rezultat je skroman.** U backtestu je prosjek +0,17R po tradeu, a godišnje oko +4 % na kapital. Gubitni tjedni i mjeseci su normalni. Demo nije live: Binance upozorava da se demo tržišni podaci razlikuju od stvarnih.
- **Kad pošalješ izvještaje**, rezultat iz demo načina usporedit ću s backtestom: tjedni izvještaj paper načina, dnevne Telegram poruke i `docs`/`data/reports` iz integracijskog testa.
