# MILLION-X — prompt i specifikacija za Claude Code

**Verzija 2** · strategije: trend-following (A), funding arbitraža (B), VWAP (C) · pripremljeno 28. 11. 2026.

> **Za Claude Code:** ovo je glavna specifikacija projekta. Pročitaj je cijelu prije bilo kakve akcije i drži se pravila iz sekcije 0.

Kontekst: vlasnik sam projekta MILLION-X AI. Bot zasad radi samo na Binance Demo Trading računu (demo sredstva).

---

## 0. Pravila rada

1. Sa mnom komuniciraj na hrvatskom. Kod, nazivi, commitovi i komentari u kodu su na engleskom. U kodu je svako vrijeme u UTC; u izvještajima prikaži i lokalno vrijeme (Europe/Zagreb).
2. Ako ova datoteka još nije u repozitoriju, spremi je kao `docs/BOT_SPEC.md`. Ona je izvor istine; kad se dogovorimo za promjenu, ažuriraj je.
3. Prvo istraži repozitorij. Ako već postoji kod bota, analiziraj ga i predloži što zadržati, a što zamijeniti. Ništa postojeće ne briši i ne prepisuj bez mog odobrenja.
4. Za Binance API ne oslanjaj se na pamćenje. Prije pisanja koda koji zove API pročitaj aktualnu službenu dokumentaciju i changelog na developers.binance.com (USDⓈ-M Futures, Spot, Spot Demo Mode, Wallet), barem sve promjene od studenog 2025. Činjenice iz sekcije 5 provjerene su u studenom 2026., ali API se mijenja: ako se nešto razlikuje, vrijedi dokumentacija — i javi mi razliku.
5. Radi u fazama (sekcija 13). Nakon svake komponente pokreni testove i pokaži izlaz; ne tvrdi da nešto radi ako nije testirano. Na kraju svake faze stani, pokaži sažetak, rezultate testova i otvorena pitanja te čekaj moje "nastavi".
6. Ako je nešto nejasno ili kontradiktorno, pitaj me prije nego što pretpostaviš. Ne izmišljaj podatke, endpointe ni rezultate.
7. Iskreni rezultati: nikad ne tvrdi da je strategija profitabilna bez backtest dokaza nakon svih troškova. Prikaži i loše rezultate. Ne podešavaj parametre dok rezultat "ne izgleda dobro" — to je overfitting.
8. Sigurnost: API ključevi samo u `.env` (u `.gitignore`), nikad u kodu, logovima ni commitovima. Ključ nikad nema pravo povlačenja sredstava (withdrawals); za live uključi IP whitelist.
9. Zadani način rada je DEMO. Live trgovanje je zabranjeno dok ga ja izričito ne odobrim (Faza 7).

## 1. Cilj

Bot za Binance USDⓈ-M perpetual futures (i spot, za arbitražu) s tri strategije i zajedničkim upravljanjem rizikom:

| | Strategija | Okvir | Simboli (zadano, u configu) |
|---|---|---|---|
| A | Trend-following: breakout + trailing stop | 4h | BTCUSDT, ETHUSDT, SOLUSDT |
| B | Funding/basis arbitraža: long spot + short perp | obračuni fundinga | likvidni crypto altcoini, bez simbola iz A i C |
| C | VWAP: pullback u trendu (C1) i mean reversion u rangeu (C2) | 15m (VWAP iz 1m) | BTCUSDT, ETHUSDT |

**Glavni princip:** gubitak po tradeu je mali i unaprijed poznat, a dobitne pozicije puštamo da rastu uz zaštitu trailing stopom.

**Realno očekivanje:** nijedan bot ne može garantirati profit. Cilj je pozitivno očekivanje nakon svih troškova uz kontroliran drawdown. Strategija koja ne prođe testove iz sekcije 10 ostaje isključena (`enabled: false`); bot radi samo sa strategijama koje prođu.

**Pojmovi**
- **Ukupni kapital** = trenutna vrijednost spot i USDⓈ-M futures walleta u USDT.
- **1R** = početni rizik tradea = |ulaz − početni stop| × količina. Rezultati se mjere u R.
- **Troškovi tradea** = fee ulaza + fee izlaza preko stopa (taker) + procijenjeni slippage na oba kraja.

## 2. Filozofija: ovaj bot vodimo kao da je to naš vlastiti novac

Ova načela vrijede uvijek, a posebno kad nešto u specifikaciji nije izričito definirano:

1. **Prvo preživjeti.** Nijedan trade, dan ni tjedan ne smije napraviti štetu od koje se teško oporaviti. Gubitak od 50% traži +100% za povratak.
2. **Prvo dokazana prednost (edge), tek onda veći ulog.** Ulog se povećava tek kad stvarni rezultati potvrde backtest (plan skaliranja u Fazi 7), nikad zbog uvjerenja ili nestrpljenja.
3. **Troškovi ubijaju male prednosti.** Bolje manje tradeova, a kvalitetnijih. Najčešće je najbolji trade — nikakav trade.
4. **Bogatstvo dolazi iz compoundinga.** Rizik je postotak trenutnog kapitala: dobitci sami povećavaju pozicije, gubitci ih sami smanjuju.
5. **Nizovi gubitaka su normalni.** Kroz nekoliko stotina tradeova niz od 10 gubitaka zaredom je vrlo vjerojatan. Veličine pozicija moraju to preživjeti bez promjene pravila.
6. **Poluga nije cilj.** Poluga je posljedica veličine pozicije iz risk pravila, nikad način da se "ubrza" zarada.
7. **I burza je rizik** (sjeti se FTX-a 2022.). Na burzi drži samo kapital potreban za trgovanje. Bot nikad nema pravo povlačenja; dio dobiti vlasnik povremeno ručno prebacuje s burze.

## 3. Lekcije iz dosadašnjeg bota (obavezno uvažiti)

U dosadašnjim paper tradeovima (većinom gubitnim) uočeno je:
1. Stop-lossovi od 0,4–0,7% bili su preuski — izbacivao ih je obični tržišni šum.
2. Omjer nagrade i rizika nakon fee-a bio je prenizak. Filtar koji blokira takve tradeove je dobar — zadrži ga.
3. Bot je istovremeno otvarao korelirane longove na više coinova — to je zapravo jedna velika opklada.

Rješenja u ovoj specifikaciji: stopovi prema volatilnosti (ATR) s minimalnom udaljenošću, troškovni i R:R filtar prije ulaza, limit korelirane izloženosti (sekcije 6 i 7).

## 4. Tehnologija i struktura

- Python 3.11+ (ako postojeći projekt koristi drugi jezik, predloži hoćemo li ostati na njemu).
- Exchange sloj: ccxt (ima `enableDemoTrading` za Binance) ili službeni Binance SDK (`binance-sdk-derivatives-trading-usds-futures`). Odaberi nakon što provjeriš da podržava demo endpointe, Algo Order API za stopove i user data stream. Što biblioteka ne podržava, implementiraj direktnim potpisanim REST pozivima iza istog sučelja.
- pandas/numpy, pydantic (validacija configa), YAML config + `.env`, SQLite (stanje, nalozi, tradeovi, funding), parquet (povijesni podaci), asyncio, pytest, strukturirani logovi.
- Obavijesti: Telegram (token i chat ID u `.env`), opcionalno.
- CLI: `download-data`, `backtest`, `paper` (signali bez naloga), `demo`, `live`, `status`, `kill`.

Predložena struktura (prilagodi postojećem kodu):

```
config/       settings.yaml + pydantic shema
exchange/     Binance adapter: spot + USDⓈ-M, demo/live, filtri, rate limit, algo nalozi
data/         preuzimanje i spremanje podataka, live feed (WebSocket + REST fallback)
indicators/   ATR, EMA, ADX, Donchian, VWAP + σ-bandovi (čiste funkcije)
regime/       klasifikator režima tržišta
strategies/   trend_a.py, funding_b.py, vwap_c.py (čiste funkcije, bez I/O)
risk/         veličina pozicije, limiti, kill switch
execution/    order manager, stopovi, rekoncilijacija
portfolio/    stanje i PnL (fee, funding i basis odvojeno)
backtest/     engine, troškovi, izvještaji, walk-forward
monitoring/   logovi, Telegram, dnevni izvještaj, heartbeat
tests/
```

Isti kod strategija i risk pravila koristi se u backtestu te u `paper`, `demo` i `live` načinu.

## 5. Binance činjenice (provjereno 11/2026 — ponovno provjeri u dokumentaciji)

- **Demo endpointi.** USDⓈ-M Futures: REST `https://demo-fapi.binance.com`, WebSocket `wss://demo-fstream.binance.com`. Spot Demo Mode: REST `https://demo-api.binance.com/api`, market streamovi `wss://demo-stream.binance.com/ws`. Live: `https://fapi.binance.com` i `https://api.binance.com`. Demo API ključ kreira se u Binance Demo Trading sučelju. Točne WebSocket putanje provjeri u dokumentaciji.
- **Demo nije live.** Binance upozorava da demo tržišni podaci nisu isto što i stvarni; dobar rezultat u demo načinu ne dokazuje rezultat na live.
- **Stop i TP nalozi idu preko Algo Order API-ja** (od 9. 12. 2025.). Uvjetni nalozi (STOP_MARKET, TAKE_PROFIT_MARKET, STOP, TAKE_PROFIT, TRAILING_STOP_MARKET) više se ne šalju preko `POST /fapi/v1/order` (greška -4120), nego preko `POST /fapi/v1/algoOrder` s `algoType=CONDITIONAL`. Status prati preko `ALGO_UPDATE` eventa u user data streamu i algo query endpointa; razlozi odbijanja okidanja također dolaze u `ALGO_UPDATE` (stari event `CONDITIONAL_ORDER_TRIGGER_REJECT` je ukinut). Provjeri podržava li odabrana biblioteka ovo.
- **Parametri algo naloga:** `workingType` je `MARK_PRICE` ili `CONTRACT_PRICE` (zadano `CONTRACT_PRICE`, zato ga uvijek šalji eksplicitno). `closePosition=true` ne smije se slati s `quantity` ni s `reduceOnly`. `reduceOnly` ne radi u Hedge Modeu. `priceProtect` zadano `false`. `clientAlgoId` mora biti jedinstven među otvorenim nalozima.
- **Limit uvjetnih naloga:** prema changelogu ukupno 200 na svim simbolima; stranica pravila trgovanja navodi i 10 po poziciji. Bot koristi najviše 2 po poziciji.
- **Funding interval nije uvijek 8h.** Interval po simbolu dohvati preko `GET /fapi/v1/fundingInfo`: vraća samo simbole s prilagođenim intervalom ili cap/floorom, ostali su na zadanih 8h. Interval se može promijeniti (npr. na 1h kad funding udari u cap/floor), pa ga osvježavaj barem svakih sat vremena. Povijest: `GET /fapi/v1/fundingRate` (dijeli rate limit s `fundingInfo`).
- **Income:** `GET /fapi/v1/income` više ne podržava parametar `page` — koristi `startTime`/`endTime`.
- **TradFi perpovi:** Binance ima i perpove na dionice i slično (funding tipa `Special`). Bot trguje isključivo crypto perpove.
- **Fee.** Regular korisnik na USDⓈ-M: maker 0,02%, taker 0,05%; uz plaćanje fee-a u BNB-u popust 10%. Spot za regular korisnika: 0,1% (provjeri). Stvarne stope uvijek dohvati s API-ja (`GET /fapi/v1/commissionRate` i spot endpoint za commission) i koristi njih.
- **ADL.** Procjena rizika auto-deleveraginga po poziciji: `GET /fapi/v1/adlQuantile`.
- **Transfer spot ↔ futures:** `POST /sapi/v1/asset/transfer` (tip `MAIN_UMFUTURE` i obrnuti smjer); ključ treba opciju "Permits Universal Transfer" (to nije pravo povlačenja). Provjeri radi li u demo načinu; ako ne radi, pretpostavi ručnu raspodjelu sredstava i šalji upozorenje kad je transfer potreban.
- **Filtri simbola** iz `exchangeInfo` (tickSize, stepSize, minNotional, max količina) poštuju se na svakom nalogu. Prati rate limite (težine u headerima) i sinkronizaciju vremena (`recvWindow`).
- **Postavke računa:** one-way position mode, isolated margin po simbolu, single-asset mode (isolated margin ne radi u Multi-Assets modu — provjeri), poluga se postavlja eksplicitno po simbolu prije prvog ulaza. Promjena position modea može vratiti grešku -4531 ako COIN-M ima otvorene pozicije ili naloge — tada mi javi.

## 6. Upravljanje rizikom (ima prednost nad svim signalima)

Zadane vrijednosti su u configu; mijenjam ih samo ja.

**Po tradeu (A i C)**
- Rizik po tradeu (1R): A 0,4% ukupnog kapitala, C 0,2%. Tvrdi maksimum u kodu: 1%.
- Veličina pozicije = (trenutni ukupni kapital × rizik%) / udaljenost do stopa, zaokruženo naniže na stepSize. Ako je ispod minNotional — nema tradea.
- Efektivna poluga pozicije ≤ 3x.

**Portfelj**
- Ukupni otvoreni rizik A + C ≤ 2% ukupnog kapitala. Otvoreni rizik pozicije = gubitak ako se aktivira trenutni stop (kad je stop na breakevenu ili bolje, rizik je 0).
- Korelacija: svi crypto coinovi su jedna grupa — otvoreni rizik A + C u istom smjeru ≤ 1,2% ukupnog kapitala. B je delta-neutralna i ne ulazi u ovaj limit.
- B: po simbolu ≤ 8% ukupnog kapitala (nominala jedne noge), najviše 5 simbola, ukupno ≤ 30%.
- Prije svakog naloga provjeri slobodni margin; u futures walletu uvijek ostavi ≥ 25% slobodno.
- Vlasništvo simbola: jedan simbol u jednom trenutku drži samo jedna strategija. Ako A drži BTCUSDT, C na BTCUSDT ne otvara ulaze (i obrnuto); kod istovremenog signala prednost ima A. Univerzum B se ne preklapa sa simbolima iz A i C (one-way mode bi inače spojio pozicije).

**Zaštitni mehanizmi**
- Dnevni limit: pad ukupnog kapitala (realizirano + nerealizirano) od 2% od početka UTC dana → nema novih ulaza do sljedećeg UTC dana. Postojeće pozicije vode se svojim stopovima. Obavijest.
- Niz gubitaka: 3 uzastopna gubitna tradea u istoj strategiji → ta strategija pauzira 24 sata.
- Drawdown od vrha kapitala: −10% → nove pozicije upola manje, sve dok se kapital ne vrati iznad −5% od vrha; −15% → kill switch: zatvori direkcionalne pozicije, zatvori arbitražu (obje noge zajedno), zaustavi bot, traži ručni restart.
- Uvijek zabranjeno: martingale, dokupljivanje gubitne pozicije (averaging down), pomicanje stopa dalje od cijene, povećanje rizika nakon gubitka.
- Nema pozicije bez stopa (A i C): odmah nakon izvršenja ulaza postavi stop na burzi. Ako stop nije potvrđen u 10 sekundi → odmah zatvori poziciju market nalogom i javi grešku. Za B (hedgirana pozicija) vrijedi pravilo iz 8.4: short noga ima zaštitni stop prije likvidacijske cijene, spot noga nema stop.
- Ako `ALGO_UPDATE` javi da je stop odbijen, istekao ili otkazan bez naše akcije → odmah postavi novi stop ili zatvori poziciju.
- Stari podaci ili prekid veze: ako zadnja zatvorena svijeća kasni više od 2 intervala ili WebSocket ne radi → nema novih ulaza; stopovi na burzi ostaju. Nakon 5 uzastopnih API grešaka → pauza i obavijest.
- Rekoncilijacija pri pokretanju i svakih 5 minuta: burza je izvor istine. Učitaj pozicije i otvorene (i algo) naloge, usporedi s lokalnim stanjem, a poziciji bez stopa odmah postavi stop.
- Idempotentnost: svaki nalog ima jedinstveni client ID (`newClientOrderId` / `clientAlgoId`); nakon reconnecta nema dvostrukih ulaza.

## 7. Ulazi i izlazi — zajednička pravila za A i C

Ovo je najvažniji dio: gubici moraju biti mali i unaprijed poznati, a dobit se ne ograničava fiksnim ciljem nego se štiti trailingom.

### 7.1 Prije ulaza (svi uvjeti moraju vrijediti)

1. Signal je potvrđen na **zatvorenoj** svijeći, nikad na svijeći u nastajanju.
2. Režim tržišta dopušta tu strategiju i taj smjer (8.1).
3. Početni stop je na logičnoj razini i nikad uži od minimuma: A 1,5 × ATR(14, 4h), C 1,0 × ATR(14, 15m).
4. Troškovni filtar: troškovi tradea ≤ 10% od 1R (A), ≤ 20% od 1R (C). Ako bi stop morao biti uži, trade se preskače — stop se nikad ne sužava da bi pozicija bila veća.
5. R:R filtar (C): (udaljenost do cilja − troškovi) / (udaljenost do stopa + troškovi) ≥ 1,5. Cilj je definiran u 8.3.
6. Funding filtar: nema ulaza ako bi pozicija trenutno plaćala funding veći od 50% godišnje (annualizirano prema intervalu simbola).
7. Risk limiti iz sekcije 6 dopuštaju trade.
8. Likvidnost: procjena slippagea iz dubine knjige ≤ 5 bps (BTC, ETH) ili ≤ 10 bps (ostali), inače nema ulaza.

### 7.2 Izlazi

1. **Početni stop** — STOP_MARKET na burzi preko Algo Order API-ja, s `reduceOnly=true` i količinom jednakom poziciji, `workingType=MARK_PRICE` (štiti od kratkih wickova; u configu), `priceProtect=false` (stop mora okinuti). Ne koristi `closePosition`: ne smije se kombinirati s `quantity` ni `reduceOnly`, a dokumentacija ne kaže smije li postojati više takvih stopova u istom smjeru — s `reduceOnly` stopovima novi stop možeš sigurno postaviti prije otkazivanja starog. Nakon svakog djelomičnog izvršenja uskladi količinu stopa s pozicijom. Gubitak je ograničen na oko 1R plus slippage; u ekstremnim uvjetima (gap, flash crash) može biti i veći — zato su limiti portfelja konzervativni.
2. **Breakeven** — kad trade dosegne +1R, stop ide na ulaznu cijenu pomaknutu za troškove u korist pozicije (long: ulaz + troškovi, short: ulaz − troškovi). U backtestu usporedi s varijantama +1,5R i bez breakevena (prerani breakeven zna povećati broj stop-outova).
3. **Djelomični take-profit** — A: 33% pozicije na +2R; C1: 50% na +2R; C2: cijela pozicija na cilju (8.3). Ostatak pozicije kod A i C1 ide na trailing.
4. **Trailing stop (Chandelier)** — za long: najviši high od ulaza − k × ATR; za short: najniži low od ulaza + k × ATR. A: k = 3, ATR(22, 4h); C1: k = 2, ATR(14, 15m). Ažurira se samo na zatvaranju svijeće i nikad se ne pomiče protiv pozicije: za long novi stop = max(trenutni stop, Chandelier razina), za short min(…). Na burzi uvijek mora postojati aktivan stop: prvo postavi novi, zatim otkaži stari.
5. **Time stop** — ako trade unutar N svijeća od ulaza nijednom ne dosegne +0,5R, izađi (A: 20 svijeća 4h; C1: 16 svijeća 15m; C2: 8 svijeća 15m). Za A u backtestu usporedi i varijantu bez time stopa.
6. **Signalni izlazi** — specifični za strategiju (8.2, 8.3).
7. **Funding izlaz** — ako otvorena pozicija plaća funding veći od 100% godišnje dva obračuna zaredom, zatvori je.
8. **Prisilni izlazi** — kill switch, najava delistinga simbola.

## 8. Strategije

### 8.1 Režim tržišta (4h, po simbolu)

- **TREND gore:** ADX(14) > 25, EMA50 > EMA200 i cijena iznad EMA200. **TREND dolje:** simetrično.
- **RANGE:** ADX(14) < 20.
- **NEUTRAL:** sve ostalo.
- Dopuštene strategije: TREND → A i C1, samo u smjeru trenda; RANGE → C2; NEUTRAL → bez novih ulaza (opcija u configu: C2 s pola rizika).
- Promjena režima ne zatvara otvorene pozicije; njima upravljaju njihova izlazna pravila.

### 8.2 Strategija A — trend-following (4h)

Ulaz long (short je simetričan):
1. Režim TREND gore.
2. 4h svijeća zatvori iznad najvišeg high-a prethodnih 20 svijeća (Donchian 20, bez trenutne svijeće) — proboj potvrđen zatvaranjem, ne samo wickom.
3. Volumen te svijeće ≥ 1,2 × prosjek volumena prethodnih 20 svijeća.
4. ATR(14)/cijena nije u gornjih 10% vrijednosti zadnjih 365 dana (ne ulazimo u ekstremni kaos).
5. Ulaz: market nalog odmah nakon zatvaranja signalne svijeće (u backtestu: cijena otvaranja sljedeće svijeće + slippage).
6. Početni stop: ulaz − 2 × ATR(14, 4h); raspon za test osjetljivosti 1,5–3.

Izlaz: pravila iz 7.2 (breakeven na +1R, 33% na +2R, Chandelier 3 × ATR(22), time stop 20 svijeća).

Dopuštene varijante za test (i ništa više): izlaz na 4h zatvaranju ispod najnižeg low-a zadnjih 10 svijeća (Donchian 10) umjesto Chandeliera; bez ADX uvjeta u režimu (samo EMA filter), jer ADX kasni na početku trenda.

### 8.3 Strategija C — VWAP (15m)

**Izračun**
- Dnevni VWAP s resetom u 00:00 UTC: Σ(tipična cijena × volumen) / Σ(volumen), tipična cijena = (H + L + C) / 3, iz 1m svijeća perpetuala.
- σ-bandovi ±1σ, ±2σ, ±3σ; σ je volumenom ponderirana standardna devijacija tipične cijene oko VWAP-a od početka dana.
- Tjedni anchored VWAP od ponedjeljka 00:00 UTC (filter smjera).
- Prvih 60 minuta nakon dnevnog reseta nema novih ulaza (VWAP je još nestabilan).
- C je intraday: nema novih ulaza nakon 22:00 UTC, a sve otvorene C pozicije zatvaraju se u 23:55 UTC, prije reseta dnevnog VWAP-a.
- Signali se računaju na zatvaranju 15m svijeće, samo iz podataka do tog trenutka.
- C je najosjetljivija na troškove. Ako ne prođe kriterije iz sekcije 10 ni s maker varijantom ulaza, ostaje isključena.

**C1 — pullback u trendu** (režim TREND, samo u smjeru 4h trenda). Long (short simetrično):
1. Cijena je iznad tjednog anchored VWAP-a, a prije pullbacka bila je iznad dnevnog VWAP-a.
2. Pullback: low 15m svijeće dotakne zonu između dnevnog VWAP-a i −1σ, a nijedna svijeća pullbacka ne zatvori ispod −2σ.
3. Potvrda: 15m svijeća zatvori natrag iznad dnevnog VWAP-a, s volumenom ≥ prosjek zadnjih 20 svijeća.
4. Ulaz: market nalog odmah nakon potvrde. Varijanta za test: post-only limit na dnevnom VWAP-u (maker fee, ali bez potvrde), vrijedi 2 svijeće.
5. Stop: najniži low pullbacka − 0,3 × ATR(14, 15m), a najmanje 1 × ATR(14, 15m) od ulaza.
6. Cilj (za R:R filtar i TP1): +2R, zatvara se 50% pozicije. Ostatak: Chandelier 2 × ATR(14, 15m).
7. Signalni izlaz: dva uzastopna 15m zatvaranja ispod dnevnog VWAP-a → izlaz iz cijele pozicije.

**C2 — mean reversion u rangeu** (režim RANGE). Short (long simetrično):
1. 15m svijeća zatvori iznad +2σ, a sljedeća zatvori natrag ispod +2σ (odbijanje).
2. Nije "trend dan": tog dana cijena nije provela više od 6 uzastopnih 15m svijeća iznad +2σ ili ispod −2σ; inače C2 na tom simbolu taj dan ne trguje.
3. Ulaz: market nalog odmah nakon svijeće odbijanja. Varijanta za test: post-only limit na +2σ.
4. Stop: dalja od dviju razina — najviši high zadnjih dviju svijeća + 0,3 × ATR(14, 15m) ili +3σ — a najmanje 1 × ATR(14, 15m) od ulaza.
5. Cilj: dnevni VWAP (cijela pozicija), `reduceOnly` limit nalog koji se ažurira na svakoj 15m svijeći jer se VWAP pomiče. R:R filtar se računa prema VWAP-u u trenutku ulaza. Varijanta za test: 50% na pola puta do VWAP-a.
6. Time stop: 8 svijeća (2 sata) bez dosezanja +0,5R → izlaz. C2 nema trailing.
7. Opcionalno: nema C2 ulaza 30 minuta prije i poslije makro događaja s ručne liste u configu (FOMC, CPI…).

### 8.4 Strategija B — funding/basis arbitraža

**Univerzum** (osvježava se dnevno):
- Crypto USDⓈ-M perpetuali koji imaju i spot par (XXXUSDT) na Binanceu.
- 24h volumen perpa ≥ 50 mil. USDT i spota ≥ 10 mil. USDT (config); listani ≥ 60 dana.
- Isključeni: simboli iz A i C, stablecoini, TradFi perpovi, tokeni s oznakom monitoringa ili najavljenim delistingom.

**Izračun:** godišnji funding = funding rate × (24 / interval u satima) × 365, s intervalom po simbolu iz `fundingInfo`.

**Ulaz** (svi uvjeti):
1. Prosjek godišnjeg fundinga u zadnja 72 sata ≥ 25% i zadnji obračun ≥ 15% godišnje (predfiltar).
2. Test troškova (glavni uvjet): očekivani funding za planirano držanje od 14 dana, uz konzervativnu pretpostavku da funding padne na pola 72h prosjeka, ≥ 1,5 × ukupni troškovi obje noge (spot i perp, ulaz i izlaz, slippage).
3. Perp nije ispod spota više od 0,1%.
4. Dubina knjige na oba tržišta dopušta planiranu veličinu uz slippage ≤ 10 bps.

**Izvršenje**
- Kupi spot i shortaj perp u istoj količini baznog coina (zaokruži na zajednički stepSize oba tržišta).
- Ulaz u 5 dijelova. U svakom dijelu prvo se izvršava noga na tržištu s manjom likvidnošću, odmah zatim druga. Ako druga noga ne prođe u 5 sekundi → zatvori višak prve. Neto delta mora ostati unutar ±2% nominale pozicije.
- Short noga: isolated, poluga ≤ 2x. Prati margin ratio: kad prijeđe prag iz configa, dodaj margin (endpoint za izmjenu isolated margina, npr. `POST /fapi/v1/positionMargin` — provjeri; uz transfer sa spota ako treba) ili smanji obje noge jednako. Obavijest u svakom slučaju.
- Short noga uvijek ima zaštitni STOP_MARKET (Algo Order, `reduceOnly`, `workingType=MARK_PRICE`) na pola puta između ulaza i likvidacijske cijene, za slučaj da bot ne radi kad cijena naglo skoči. Ažuriraj ga nakon svake promjene margina. Ako se okine, bot čim može prodaje spot nogu iste količine i šalje obavijest (do tada je spot noga nehedgirana).
- Prati `adlQuantile`; ako je na najvišoj razini (provjeri skalu u dokumentaciji) → smanji poziciju.

**Izlaz** (bilo koji uvjet; uvijek se zatvaraju obje noge zajedno, istim postupkom u dijelovima):
1. Prosjek godišnjeg fundinga u zadnja 24 sata < 5% ili je zbroj fundinga u zadnja 24 sata negativan.
2. Neto delta izvan tolerancije koju se ne može popraviti.
3. Margin ili ADL rizik.
4. Najava delistinga ili oznaka monitoringa.
5. Kill switch.

Minimalno držanje je 24 sata, osim kod izlaza 2–5 (sprječava vrtnju ulaz–izlaz).

**PnL:** funding primitci (income `FUNDING_FEE` i `ACCOUNT_UPDATE` event), fee i basis prate se odvojeno.

Napomena: s regular fee stopama prilike će biti rijetke, a funding na velikim coinovima često ne pokriva troškove. To je očekivano — u backtestu izvijesti koliko često uvjeti prolaze.

## 9. Izvršenje naloga

- Ulazi: market ili post-only limit, ovisno o strategiji i varijanti. Post-only limit koji se ne izvrši u zadanom roku otkazuje se.
- Stopovi: STOP_MARKET preko Algo Order API-ja (7.2).
- Take-profit: `reduceOnly` limit nalog (maker) ili TAKE_PROFIT_MARKET algo nalog (config).
- Prije svakog naloga: provjera filtera simbola, slobodnog margina i risk limita.
- Stanje naloga i pozicija prati preko user data streama (s obnavljanjem listenKeya), uz REST fallback.
- Svaka akcija (signal, nalog, izvršenje, promjena stopa, greška) ide u log i u SQLite audit trail.

## 10. Backtest i validacija (bez ovoga nema demo ni live)

**Podaci**
- Perpovi: 4h i 15m klineovi za A i C, 1m za C (VWAP); spot i perp 1h klineovi za B; povijest fundinga (interval izračunaj iz vremena obračuna). Od 2020. ili od listinga. Izvor: data.binance.vision i/ili REST; spremi lokalno (parquet) i provjeri rupe u podacima.

**Realističnost**
- Bez lookahead biasa: signal na zatvorenoj svijeći, izvršenje na otvaranju sljedeće + slippage; VWAP i indikatori samo iz prošlih podataka.
- Ako su stop i cilj oba mogući unutar iste svijeće → pretpostavi da je stop pogođen prvi.
- Limit/post-only nalog smatra se izvršenim tek kad cijena prođe kroz razinu, ne kad je samo dotakne.
- Fee: taker za market i stop naloge, maker samo za izvršene limit naloge; stope iz configa.
- Slippage: zadano 2 bps (BTC, ETH) i 5 bps (ostali); na stopovima dvostruko.
- Funding: na svaku otvorenu perp poziciju u trenutku svakog obračuna.

**Metrike** (po strategiji samostalno i za cijeli portfelj s risk limitima): neto PnL, CAGR, max drawdown i njegovo trajanje, Sharpe, Sortino, profit factor, win rate, prosječni dobitak i gubitak u R, expectancy u R, broj tradeova, plaćeni fee, funding PnL, najgori dan i mjesec, distribucija R, equity krivulja. Posebno prikaži ekstremne dane (npr. 10. 10. 2025.).

**Validacija**
- In-sample 2020–2023, out-of-sample (OOS) od 2024. do danas. OOS se ne gleda dok se parametri ne zamrznu.
- Walk-forward na in-sample dijelu.
- Osjetljivost: rezultat mora biti stabilan i za susjedne vrijednosti parametara, ne samo u jednoj točki.
- Monte Carlo redoslijeda tradeova (distribucija max drawdowna).
- Testiraj samo varijante navedene u ovoj specifikaciji i uz rezultate prijavi njihov ukupni broj.

**Kriteriji za uključivanje** (`enabled: true`) — na OOS dijelu, nakon svih troškova, sa zadanim rizikom po tradeu:
- A: expectancy > 0, profit factor ≥ 1,3, max drawdown ≤ 15%, najmanje 30 tradeova.
- C (C1 i C2 ocjenjuju se odvojeno): expectancy > 0, profit factor ≥ 1,3, max drawdown ≤ 10%, najmanje 100 tradeova.
- B: pozitivan neto prinos nakon troškova, max drawdown ≤ 5% kapitala uloženog u B.

Strategija koja ne prođe ostaje isključena, a ti mi javiš rezultat. Ne mijenjaj parametre da bi prošla.

## 11. Monitoring

- Obavijesti (Telegram ili konzola): ulaz, izlaz, pomak stopa, greške, dnevni limit, pauza, kill switch.
- Dnevni izvještaj u 00:05 UTC: PnL po strategiji, otvorene pozicije i rizik, funding primitci, fee, odstupanje od backtesta.
- Heartbeat: ako bot 10 minuta ne javi status → upozorenje.
- `status` prikazuje pozicije, stopove, otvoreni rizik i stanje limita; `kill` radi isto što i kill switch.

## 12. Testovi (minimum)

- Unit: veličina pozicije i zaokruživanje na filtre; troškovni i R:R filtar; ATR, EMA, ADX, Donchian; VWAP i σ-bandovi (usporedba s ručnim izračunom); annualizacija fundinga za intervale 1h, 4h i 8h; trailing stop se nikad ne pomiče protiv pozicije; dnevni limit, drawdown pravila i limit korelacije; vlasništvo simbola.
- Integracijski (demo): postavljanje, izmjena i otkazivanje algo stopa; restart bota s otvorenom pozicijom (rekoncilijacija); prekid WebSocketa; djelomično izvršenje arbitraže.
- Sigurnosni: odbijen nalog, API greške, istek listenKeya — bot nikad ne smije ostati s pozicijom bez stopa.

## 13. Faze rada

- **Faza 0 — analiza i plan:** pregled repozitorija, provjera Binance dokumentacije (sekcija 5), prijedlog arhitekture, otvorena pitanja. Bez pisanja koda. Čekaj odobrenje.
- **Faza 1 — temelji:** struktura, config, exchange adapter (demo), preuzimanje podataka, testovi.
- **Faza 2 — backtest engine:** troškovi, funding, izvještaji; testovi točnosti na ručno izračunatim primjerima.
- **Faza 3 — strategija A** s izlaznim pravilima + backtest izvještaj.
- **Faza 4 — strategija C (VWAP)** + backtest izvještaj.
- **Faza 5 — strategija B** + backtest izvještaj.
- **Faza 6 — rad uživo bez rizika:** risk manager, izvršenje, rekoncilijacija; zatim `paper` na live podacima (bez naloga) 1 tjedan, pa `demo` na Binance Demo Tradingu najmanje 4 tjedna, uz usporedbu s backtestom.
- **Faza 7 — live, samo uz moje izričito odobrenje:** `--live` flag i potvrda pri pokretanju, isti limiti kao u demo. Plan skaliranja:
  - Početak: mali dio planiranog kapitala (iznos u configu) i rizik po tradeu upola od zadanog (A 0,2%, C 0,1%); B najviše 2 simbola.
  - Povećanje na zadani rizik tek nakon najmanje 50 live tradeova (A + C) i 2 mjeseca, ako su expectancy i drawdown unutar raspona iz backtesta (5.–95. percentil Monte Carla). Svako daljnje povećanje odlučujem ja; tvrdi maksimum iz sekcije 6 ostaje.
  - Ako live rezultati izađu izvan tog raspona → rizik se automatski vraća na pola i stiže obavijest; ako se odstupanje nastavi još 20 tradeova → strategija se isključuje do analize.

## 14. Što ne radiš

- Ne uključuješ live bez moje potvrde i ne mijenjaš risk limite sam.
- Ne koristiš LLM/AI za odluke o nalozima — odluke su deterministička pravila koja se mogu backtestirati. AI smije služiti samo za izvještaje i objašnjenja.
- Ne dodaješ strategije, indikatore ni simbole izvan specifikacije bez pitanja.
- Ne skrivaš loše rezultate i ne uljepšavaš backtest.

## 15. Posebno se posveti ulaznoj i izlaznoj strategiji da gubitke svedemo na minimum a dobitke na maximum

Nakon čitanja ove datoteke javi: kako si je razumio (5–10 točaka), što si našao u repozitoriju, što se u Binance dokumentaciji razlikuje od sekcije 5, plan za Fazu 1 i pitanja za mene.

---

**Dodatak vlasnika (28. 11. 2026.):** kad sve usavršimo, napravit ćemo aplikaciju preko GitHuba za ovaj projekt da mogu testirati preko mobitela. Ako bude radila dobro, stavit ćemo je na server.
