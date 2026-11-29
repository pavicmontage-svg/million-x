# MILLION-X — prompt i specifikacija za Claude Code

**Verzija 2.2** · strategije: trend-following (A), funding arbitraža (B), VWAP (C) · pripremljeno 28. 11. 2026., ažurirano 29. 11. 2026. (odluke vlasnika nakon Faze 0 – vidi Dodatak A)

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
- **Kapital bota** = USDT margin balance u USDⓈ-M futures walletu (uključuje nerealizirani PnL) + USDT i spot noge strategije B u spot walletu + BNB namijenjen za fee. Ostala imovina na računu ne računa se. Baza za veličinu pozicija = min(kapital bota, `capital_cap` iz configa). Ako je moguće, bot radi na zasebnom sub-accountu s vlastitim ključevima.
- **Vanjski tokovi novca** (uplate, isplate, prijenosi izvan bota) bilježe se komandom `cashflow` i korigiraju početak dana i vrh kapitala — nikad se ne računaju kao dobit ili gubitak.
- **1R** = početni rizik tradea = |ulaz − početni stop| × količina. Rezultati se mjere u R.
- **Troškovi tradea** = fee ulaza + fee izlaza preko stopa (taker) + procijenjeni slippage na oba kraja.
- **Otvoreni rizik pozicije** = gubitak, uključujući fee izlaza i slippage, ako se aktivira trenutni stop. Kad je stop na breakevenu ili bolje, otvoreni rizik je približno 0.

## 2. Filozofija: ovaj bot vodimo kao da je to naš vlastiti novac

Ova načela vrijede uvijek, a posebno kad nešto u specifikaciji nije izričito definirano:

1. **Prvo preživjeti.** Nijedan trade, dan ni tjedan ne smije napraviti štetu od koje se teško oporaviti. Gubitak od 50% traži +100% za povratak.
2. **Prvo dokazana prednost (edge), tek onda veći ulog.** Ulog se povećava tek kad stvarni rezultati potvrde backtest (plan skaliranja u Fazi 7), nikad zbog uvjerenja ili nestrpljenja.
3. **Troškovi ubijaju male prednosti.** Bolje manje tradeova, a kvalitetnijih. Najčešće je najbolji trade — nikakav trade.
4. **Bogatstvo dolazi iz compoundinga.** Rizik je postotak trenutnog kapitala: dobitci sami povećavaju pozicije, gubitci ih sami smanjuju.
5. **Nizovi gubitaka su normalni.** Kroz nekoliko stotina tradeova niz od 10 gubitaka zaredom je vrlo vjerojatan. Veličine pozicija moraju to preživjeti bez promjene pravila.
6. **Poluga nije cilj.** Poluga je posljedica veličine pozicije iz risk pravila, nikad način da se "ubrza" zarada.
7. **I burza je rizik** (sjeti se FTX-a 2022.). Na burzi drži samo kapital potreban za trgovanje. Bot nikad nema pravo povlačenja; dio dobiti vlasnik povremeno ručno prebacuje s burze i to bilježi komandom `cashflow`.

## 3. Lekcije iz dosadašnjeg bota (obavezno uvažiti)

U dosadašnjim paper tradeovima (većinom gubitnim) uočeno je:
1. Stop-lossovi od 0,4–0,7% bili su preuski — izbacivao ih je obični tržišni šum.
2. Omjer nagrade i rizika nakon fee-a bio je prenizak. Filtar koji blokira takve tradeove je dobar — zadrži ga.
3. Bot je istovremeno otvarao korelirane longove na više coinova — to je zapravo jedna velika opklada.

Rješenja u ovoj specifikaciji: stopovi prema volatilnosti (ATR) s minimalnom udaljenošću, troškovni i R:R filtar prije ulaza, limit korelirane izloženosti (sekcije 6 i 7).

## 4. Tehnologija i struktura

- Python 3.11+ (ako postojeći projekt koristi drugi jezik, predloži hoćemo li ostati na njemu). Isti kod radi u Dockeru na računalu vlasnika i ugrađen u Android aplikaciju (Chaquopy) – zato pydantic 1.10 (čisti Python), a YAML i parquet su opcionalni (na Androidu JSON i .npz).
- Exchange sloj: vlastiti adapter na httpx i websockets (odluka vlasnika, Faza 0), iza sučelja neovisnog o burzi, tako da se za Fazu 7 može dodati druga burza bez promjene strategija i risk koda.
- pandas/numpy, pydantic (validacija configa), YAML config + `.env`, SQLite (stanje, namjere ulaza, nalozi, izvršenja, funding, vanjski tokovi), parquet (povijesni podaci), asyncio, pytest, strukturirani logovi.
- Obavijesti: Telegram (token i chat ID u `.env`), opcionalno.
- CLI: `download-data`, `backtest`, `paper` (signali bez naloga), `demo`, `live`, `status`, `kill`, `restart --reset-peak`, `cashflow`.
- Jedna instanca: bot drži lock (npr. lock datoteku); druga instanca se odbija pokrenuti.

Predložena struktura (prilagodi postojećem kodu):

```
config/       settings.yaml + pydantic shema
exchange/     Binance adapter: spot + USDⓈ-M, demo/live, filtri, rate limit, algo nalozi
data/         preuzimanje i spremanje podataka, live feed (WebSocket + REST fallback), watchdog svježine
indicators/   ATR, EMA, ADX, Donchian, VWAP + σ-bandovi (čiste funkcije)
regime/       klasifikator režima tržišta
strategies/   trend_a.py, funding_b.py, vwap_c.py (čiste funkcije, bez I/O)
risk/         veličina pozicije, limiti, kočnice, kill switch (čiste funkcije + izvršni dio)
execution/    order manager, stopovi, rekoncilijacija
portfolio/    stanje i PnL (fee, funding i basis odvojeno), vanjski tokovi
backtest/     engine, troškovi, izvještaji, walk-forward, Monte Carlo
monitoring/   logovi, Telegram, dnevni izvještaj, heartbeat
tests/
```

Isti kod strategija i risk pravila koristi se u backtestu te u `paper`, `demo` i `live` načinu.

## 5. Binance činjenice (provjereno 11/2026 — ponovno provjeri u dokumentaciji)

- **Demo endpointi.** USDⓈ-M Futures: REST `https://demo-fapi.binance.com`, WebSocket `wss://demo-fstream.binance.com`. Spot Demo Mode: REST `https://demo-api.binance.com/api`, WebSocket API `wss://demo-ws-api.binance.com/ws-api/v3`, market streamovi `wss://demo-stream.binance.com/ws`. Live: `https://fapi.binance.com` i `https://api.binance.com`. Demo API ključ kreira se u Binance Demo Trading sučelju.
- **Futures WebSocket ima routed putanje** (stari URL-ovi ugašeni su 23. 4. 2026.): `/public` (visokofrekventni podaci, npr. depth), `/market` (klineovi, markPrice, aggTrade) i `/private` (user data: listenKey + popis eventova). Veza bez routed putanje prima samo `/public` podatke — klineovi i user data tada jednostavno ne stižu, bez ikakve greške. Ako na `/private` navodiš popis eventova, eksplicitno uključi `ORDER_TRADE_UPDATE`, `ACCOUNT_UPDATE` i `ALGO_UPDATE`. Provjeri koristi li demo iste putanje.
- **Spot user data** više ne ide preko listenKeya (ugašeno 20. 2. 2026.), nego preko WebSocket API metode `userDataStream.subscribe.signature`. To je važno za spot nogu strategije B.
- **Demo nije live.** Binance upozorava da demo tržišni podaci nisu isto što i stvarni; dobar rezultat u demo načinu ne dokazuje rezultat na live.
- **Stop i TP nalozi idu preko Algo Order API-ja** (od 9. 12. 2025.). Uvjetni nalozi (STOP_MARKET, TAKE_PROFIT_MARKET, STOP, TAKE_PROFIT, TRAILING_STOP_MARKET) više se ne šalju preko `POST /fapi/v1/order` (greška -4120), nego preko `POST /fapi/v1/algoOrder` s `algoType=CONDITIONAL`. Status prati preko `ALGO_UPDATE` eventa i algo query endpointa; razlozi odbijanja okidanja također dolaze u `ALGO_UPDATE` (stari event `CONDITIONAL_ORDER_TRIGGER_REJECT` je ukinut).
- **Parametri algo naloga:** `workingType` je `MARK_PRICE` ili `CONTRACT_PRICE` (zadano `CONTRACT_PRICE`, zato ga uvijek šalji eksplicitno). `closePosition=true` ne smije se slati s `quantity` ni s `reduceOnly`. `reduceOnly` ne radi u Hedge Modeu. `priceProtect` je zadano `false`. `clientAlgoId` mora biti jedinstven među otvorenim nalozima.
- **Limit uvjetnih naloga:** prema changelogu ukupno 200 na svim simbolima. Bot koristi najviše 3 po poziciji (stop, privremeni zamjenski stop tijekom pomaka, opcionalni TP).
- **Važne greške:** -2021 (nalog bi se odmah okinuo), -2022 (reduceOnly nalog odbijen), -1008 (preopterećenje; nalozi koji samo smanjuju ili zatvaraju poziciju imaju izuzeće — provjeri detalje), HTTP 503 s nepoznatim statusom (nalog je možda izvršen — provjeri prije ponavljanja).
- **Funding interval nije uvijek 8h.** `GET /fapi/v1/fundingInfo` vraća samo simbole s prilagođenim intervalom ili cap/floorom; za ostale je zadano 8h, ali interval svejedno potvrdi iz razmaka zadnjih obračuna u povijesti (`GET /fapi/v1/fundingRate`) ili iz `nextFundingTime`. Interval se može promijeniti (npr. na 1h kad funding udari u cap/floor), pa ga osvježavaj barem svakih sat vremena.
- **Income:** `GET /fapi/v1/income` više ne podržava parametar `page` — koristi `startTime`/`endTime`.
- **TradFi perpovi:** Binance ima i perpove na dionice, FX i slično. Prepoznaj ih iz `exchangeInfo` i isključi — bot trguje isključivo crypto perpove.
- **Povijest na burzi** (nalozi, tradeovi) može se dohvatiti samo za ograničeno razdoblje — svako izvršenje spremaj lokalno.
- **Fee.** Regular korisnik na USDⓈ-M: maker 0,02%, taker 0,05%; uz plaćanje fee-a u BNB-u popust 10%. Spot za regular korisnika: 0,1% (provjeri). Stvarne stope uvijek dohvati s API-ja (`GET /fapi/v1/commissionRate` i spot endpoint za commission) i koristi njih.
- **ADL.** Procjena rizika auto-deleveraginga po poziciji: `GET /fapi/v1/adlQuantile` (skala 0–4).
- **Transfer spot ↔ futures:** `POST /sapi/v1/asset/transfer` (tip `MAIN_UMFUTURE` i obrnuti smjer); ključ treba opciju "Permits Universal Transfer" (to nije pravo povlačenja). Provjeri radi li u demo načinu; ako ne radi, pretpostavi ručnu raspodjelu sredstava i šalji upozorenje kad je transfer potreban.
- **Filtri simbola** iz `exchangeInfo` (tickSize, stepSize, minNotional, max količina) poštuju se na svakom nalogu. Prati rate limite (težine u headerima) i sinkronizaciju vremena (`recvWindow`).
- **Postavke računa:** one-way position mode, isolated margin po simbolu, single-asset mode (isolated margin ne radi u Multi-Assets modu — provjeri), poluga se postavlja eksplicitno po simbolu prije prvog ulaza (sekcija 6). Promjena position modea može vratiti grešku -4531 ako COIN-M ima otvorene pozicije ili naloge — tada mi javi.
- **Održavanje:** tijekom održavanja (i u demo okruženju) nalozi možda neće prolaziti. Prije najavljenog održavanja (lista u configu) nema novih ulaza.

## 6. Upravljanje rizikom (ima prednost nad svim signalima)

Zadane vrijednosti su u configu; mijenjam ih samo ja.

**Po tradeu (A i C)**
- Rizik po tradeu (1R): A 0,4% kapitala bota, C 0,2%. Tvrdi maksimum u kodu: 1%. Rizik se računa od trenutnog kapitala (compounding u oba smjera).
- Veličina pozicije = (kapital bota × rizik%) / udaljenost do stopa, zaokruženo naniže na stepSize. Ako je ispod minNotional — nema tradea.
- Poluga na burzi: isolated, A i C 3x, short noga B 2x — nikad više. Efektivna poluga pozicije (nominala / kapital bota) ≤ 3x.
- Nakon svakog izvršenja provjeri `liquidationPrice` (positionRisk): kod A i C udaljenost do likvidacije mora biti barem 2× veća od udaljenosti do stopa; ako nije, dodaj margin ili zatvori poziciju. Ako nema dovoljno slobodnog margina, trade se preskače — poluga se nikad ne povećava da bi trade stao.
- Fat-finger zaštita: nijedan nalog ne smije imati nominalu veću od 35% kapitala bota (config); takav nalog se odbija i stiže obavijest.

**Portfelj**
- Korelacija: svi crypto coinovi su jedna grupa — otvoreni rizik A + C u istom smjeru ≤ 0,9% kapitala bota (zadano; to dopušta najviše dvije pune A pozicije u istom smjeru). B je delta-neutralna i ne ulazi u ovaj limit.
- Ukupni otvoreni rizik A + C ≤ 2% kapitala bota (sigurnosna mreža za slučaj da se kasnije dodaju simboli).
- B: po simbolu ≤ 8% kapitala bota (nominala jedne noge), najviše 5 simbola, ukupno ≤ 30%.
- U futures walletu uvijek ostavi ≥ 25% slobodnog margina.
- Vlasništvo simbola: jedan simbol u jednom trenutku drži samo jedna strategija. Ako A drži BTCUSDT, C na BTCUSDT ne otvara ulaze (i obrnuto); kod istovremenog signala prednost ima A. Univerzum B se ne preklapa sa simbolima iz A i C (one-way mode bi inače spojio pozicije).

**Zaštitni mehanizmi**
- Dnevni limit: pad kapitala bota (realizirano + nerealizirano, korigirano za vanjske tokove) od 2% od početka UTC dana → nema novih ulaza do sljedećeg UTC dana. Postojeće pozicije vode se svojim stopovima. Obavijest.
- Niz gubitaka: 3 uzastopna gubitna tradea u istoj strategiji → ta strategija pauzira 24 sata.
- Drawdown od vrha kapitala (korigirano za vanjske tokove): −10% → nove pozicije upola manje, sve dok se kapital ne vrati iznad −5% od vrha; −15% → kill switch.
- Kill switch (i komanda `kill`, koja radi kao zaseban proces): otkaži sve obične i algo naloge na svim simbolima, zatvori sve pozicije `reduceOnly` nalozima (arbitražu obje noge zajedno), REST-om provjeri da nema ni pozicija ni naloga, zaustavi bot. Ponovno pokretanje samo izričitom komandom vlasnika `restart --reset-peak`, koja se logira, resetira vrh kapitala i kreće s pola rizika. Pola rizika traje dok kapital ne naraste 5 % iznad vrijednosti pri restartu (config `restart_half_risk_until_gain_pct`); ranije vraćanje na puni rizik samo komandom vlasnika.
- Uvijek zabranjeno: martingale, dokupljivanje gubitne pozicije (averaging down), pomicanje stopa dalje od cijene, povećanje rizika nakon gubitka.
- Nema pozicije bez stopa (A i C): odmah nakon izvršenja ulaza postavi stop na burzi. Ako stop nije potvrđen u 10 sekundi, ili burza vrati -2021 → odmah zatvori poziciju `reduceOnly` market nalogom i javi grešku. Za B vrijedi 8.4: short noga ima fiksni zaštitni stop uz isto pravilo od 10 sekundi, spot noga nema stop.
- Ako `ALGO_UPDATE` (ili `CONDITIONAL_ORDER_TRIGGER_REJECT`, koji dokumentacija još navodi) javi da je stop odbijen, istekao ili otkazan bez naše akcije → odmah postavi novi stop ili zatvori poziciju.
- Greška -1008 pri postavljanju algo stopa tretira se kao neuspjeh stopa: pozicija se odmah zatvara `reduceOnly` market nalogom (algo endpoint nije na popisu izuzeća od -1008).
- Svaki nalog koji nije ulaz (stop, TP, time stop, signalni izlaz, zatvaranje u 23:55, kill switch, smanjenje noge B) šalje se s `reduceOnly=true`, a količina se uzima iz stvarne pozicije na burzi (positionRisk / `ACCOUNT_UPDATE`), nikad iz lokalnog stanja. Tako zakašnjeli izlaz nikad ne može otvoriti suprotnu poziciju.
- Greška -2022 kod izlaza znači "pozicija je možda već zatvorena": prvo rekoncilijacija, bez slijepog ponavljanja.
- Kad pozicija padne na 0: otkaži sve preostale obične i algo naloge na tom simbolu i potvrdi da ih nema; tek tada simbol smije u novi ulaz.
- Idempotentnost ulaza: prije slanja spremi namjeru ulaza u SQLite s determinističkim ID-om (strategija + simbol + vrijeme zatvaranja signalne svijeće). Client ID je jedinstven samo među otvorenim nalozima, pa izvršeni market ulaz nikad ne šalji ponovno naslijepo: kod timeouta, prekida veze ili HTTP 503 prvo provjeri nalog (`origClientOrderId`) i poziciju. Najviše jedan ulaz po (strategija, simbol, signalna svijeća); dok je ulaz u tijeku, simbol je zaključan.
- Provjera pri pokretanju (vlasnik, Faza 0): ako na računu postoje pozicije ili nalozi (futures, algo ili spot) koje bot nije otvorio – vlasništvo se utvrđuje iz SQLite zapisa bota, ne iz prefiksa ID-a – ili provjera ne uspije, bot ne trguje i šalje upozorenje.
- Rekoncilijacija pri pokretanju i svakih 5 minuta: burza je izvor istine. Učitaj pozicije i otvorene (i algo) naloge; poziciji bez stopa odmah postavi stop; naloge bez pozicije otkaži; ako je pozicija veća od očekivane → obavijest i nema novih ulaza na tom simbolu dok to ne riješim.
- Kočnice: najviše 30 naloga u minuti, najviše 2 ulaza po simbolu dnevno za A i 4 za C, plaćeni fee u danu ≤ 0,3% kapitala bota → pauza i obavijest (sve u configu).
- Svježina podataka: watchdog po streamu. Ako kline ili markPrice stream ne javi ništa 60 sekundi, ili zatvorena svijeća ne stigne minutu nakon očekivanog vremena → nema novih ulaza dok se podaci ne popune iz REST-a. Nakon pokretanja nema trgovanja dok stvarno ne stignu kline, markPrice i user data event. Nakon 5 uzastopnih API grešaka → pauza i obavijest.

## 7. Ulazi i izlazi — zajednička pravila za A i C

Ovo je najvažniji dio: gubici moraju biti mali i unaprijed poznati, a dobit se ne ograničava fiksnim ciljem nego se štiti trailingom.

**Definicije (isto u backtestu i uživo)**
- Svi pragovi izraženi u R (breakeven, time stop) provjeravaju se na zatvaranju svijeće; novi stop vrijedi od sljedeće svijeće.
- TP limit nalozi izvršavaju se unutar svijeće kad cijena prođe kroz razinu.
- Prosjek volumena uvijek znači prosjek prethodnih 20 svijeća, bez trenutne.

### 7.1 Prije ulaza (svi uvjeti moraju vrijediti)

1. Signal je potvrđen na **zatvorenoj** svijeći, nikad na svijeći u nastajanju.
2. Režim tržišta dopušta tu strategiju i taj smjer (8.1).
3. Početni stop je na logičnoj razini i nikad uži od minimuma: A 1,5 × ATR(14, 4h), C 1,0 × ATR(14, 15m).
4. Troškovni filtar: troškovi tradea ≤ 10% od 1R (A), ≤ 20% od 1R (C). Ako bi stop morao biti uži, trade se preskače — stop se nikad ne sužava da bi pozicija bila veća.
5. R:R filtar (C): (udaljenost do cilja − troškovi) / (udaljenost do stopa + troškovi) ≥ 1,5 za C1 (s ciljem +2R to je isto što i troškovni filtar) i ≥ 1,2 za C2 (zadano, obrazloženje u 8.3).
6. Funding filtar: nema ulaza ako bi pozicija trenutno plaćala funding veći od 50% godišnje (annualizirano prema intervalu simbola).
7. Risk limiti i kočnice iz sekcije 6 dopuštaju trade.
8. Likvidnost: procjena slippagea iz dubine knjige ≤ 5 bps (BTC, ETH) ili ≤ 10 bps (ostali), inače nema ulaza.

### 7.2 Izlazi

1. **Početni stop** — STOP_MARKET na burzi preko Algo Order API-ja, s `reduceOnly=true` i količinom iz stvarne pozicije, `workingType=MARK_PRICE` (štiti od kratkih wickova; u configu), `priceProtect=false` (stop mora okinuti). Ne koristi `closePosition`: ne smije se kombinirati s `quantity` ni `reduceOnly`, a dokumentacija ne kaže smije li postojati više takvih stopova u istom smjeru. Nakon svakog djelomičnog izvršenja uskladi količinu stopa s pozicijom. Gubitak je ograničen na oko 1R plus slippage; u ekstremnim uvjetima (gap, flash crash) može biti i veći — zato su limiti portfelja konzervativni.
2. **Breakeven** — kad se svijeća zatvori na +1R ili više, stop od sljedeće svijeće ide na ulaznu cijenu pomaknutu za troškove u korist pozicije (long: ulaz + troškovi, short: ulaz − troškovi).
3. **Djelomični take-profit** — A: 33% pozicije na +2R; C1: 50% na +2R; C2: cijela pozicija na cilju (8.3).
4. **Trailing stop (Chandelier)** — za long: najviši high od ulaza − k × ATR; za short: najniži low od ulaza + k × ATR. A: k = 3, ATR(22, 4h); C1: k = 2, ATR(14, 15m). Aktivan je od ulaza: dok Chandelier razina ne prestigne trenutni stop, ništa ne mijenja; nakon djelomičnog TP-a ostatak nastavlja po istom pravilu. Ažurira se samo na zatvaranju svijeće i nikad se ne pomiče protiv pozicije: za long novi stop = max(trenutni stop, Chandelier razina), za short min(…).
5. **Zamjena stopa** (breakeven i trailing) — postavi novi stop, a stari otkaži tek kad je novi potvrđen (REST odgovor i `ALGO_UPDATE` status NEW). Ako Binance odbije drugi `reduceOnly` stop (-2022), koristi postupak otkaži-pa-postavi; ako novi stop tada ne prođe → odmah zatvori poziciju `reduceOnly` market nalogom. Koji postupak Binance prihvaća, utvrdi integracijskim testom u demo načinu.
6. **Već prijeđena razina** — ako nova razina stopa nije sa zaštitne strane mark cijene uz mali buffer (config), odmah izađi `reduceOnly` market nalogom. Backtest to modelira isto: izlaz na otvaranju sljedeće svijeće + slippage stopa.
7. **Time stop** — ako nijedno zatvaranje unutar N svijeća od ulaza ne dosegne +0,5R, izađi (A: 20 svijeća 4h; C1: 16 svijeća 15m; C2: 8 svijeća 15m). Vrijedi samo za prvih N svijeća: čim jedno zatvaranje dosegne +0,5R, time stop je za taj trade trajno isključen.
8. **Signalni izlazi** — specifični za strategiju (8.2, 8.3).
9. **Funding izlaz** — ako otvorena pozicija plaća funding veći od 100% godišnje dva obračuna zaredom, zatvori je.
10. **Prisilni izlazi** — kill switch, zatvaranje C u 23:55 UTC, najava delistinga simbola.

## 8. Strategije

### 8.1 Režim tržišta (4h, po simbolu)

- **TREND gore:** ADX(14) > 25, EMA50 > EMA200 i cijena iznad EMA200. **TREND dolje:** simetrično.
- **RANGE:** ADX(14) < 20.
- **NEUTRAL:** sve ostalo.
- Dopuštene strategije: TREND → A i C1, samo u smjeru trenda; RANGE → C2; NEUTRAL → bez novih ulaza (opcija u configu: C2 s pola rizika).
- Promjena režima ne zatvara otvorene pozicije; njima upravljaju njihova izlazna pravila.
- Varijanta "režim bez ADX uvjeta" (sekcija 10) odnosi se samo na A; C1 uvijek koristi režim s ADX uvjetom.

### 8.2 Strategija A — trend-following (4h)

Ulaz long (short je simetričan):
1. Režim TREND gore.
2. 4h svijeća zatvori iznad najvišeg high-a prethodnih 20 svijeća (Donchian 20, bez trenutne svijeće) — proboj potvrđen zatvaranjem, ne samo wickom.
3. Volumen te svijeće ≥ 1,2 × prosjek volumena prethodnih 20 svijeća.
4. ATR(14)/cijena nije u gornjih 10% vrijednosti zadnjih 365 dana (pomični percentil samo iz prošlih podataka; prvih 365 dana podataka služi samo za zagrijavanje).
5. Ulaz: market nalog odmah nakon zatvaranja signalne svijeće (u backtestu: cijena otvaranja sljedeće svijeće + slippage).
6. Početni stop: ulaz − 2 × ATR(14, 4h).

Izlaz: pravila iz 7.2 (breakeven na +1R, 33% na +2R, Chandelier 3 × ATR(22), time stop 20 svijeća). Varijante su u tablici u sekciji 10.

### 8.3 Strategija C — VWAP (15m)

**Izračun**
- Dnevni VWAP s resetom u 00:00 UTC: Σ(tipična cijena × volumen) / Σ(volumen), tipična cijena = (H + L + C) / 3, iz 1m svijeća perpetuala.
- σ-bandovi ±1σ, ±2σ, ±3σ; σ je volumenom ponderirana standardna devijacija tipične cijene oko VWAP-a od početka dana.
- Tjedni anchored VWAP od ponedjeljka 00:00 UTC (filter smjera).
- Prije svakog signala provjeri da postoje sve 1m svijeće od 00:00 UTC (i od ponedjeljka 00:00 za tjedni VWAP); ako nedostaju, popuni ih iz REST-a ili preskoči signal.
- Prvih 60 minuta nakon dnevnog reseta nema novih ulaza (VWAP je još nestabilan).
- C je intraday: nema novih ulaza nakon 22:00 UTC, a sve otvorene C pozicije zatvaraju se u 23:55 UTC, prije reseta dnevnog VWAP-a.
- Signali se računaju na zatvaranju 15m svijeće, samo iz podataka do tog trenutka.
- C je najosjetljivija na troškove. Ako ne prođe kriterije iz sekcije 10 ni s maker varijantom ulaza, ostaje isključena.

**C1 — pullback u trendu** (režim TREND, samo u smjeru 4h trenda). Long (short simetrično):
1. Cijena je iznad tjednog anchored VWAP-a.
2. Pullback: nakon barem jednog 15m zatvaranja iznad dnevnog VWAP-a, low 15m svijeće dotakne ili probije dnevni VWAP. Low smije ići i ispod −1σ, ali ako bilo koja svijeća pullbacka zatvori ispod −1σ, setup se poništava.
3. Potvrda: 15m svijeća zatvori iznad dnevnog VWAP-a s volumenom ≥ prosjek prethodnih 20 svijeća. To može biti i ista svijeća koja je dotakla VWAP. Setup vrijedi najviše 8 svijeća od dodira.
4. Ulaz: market nalog odmah nakon potvrde.
5. Stop: najniži low pullbacka − 0,3 × ATR(14, 15m), a najmanje 1 × ATR(14, 15m) od ulaza.
6. Cilj (za R:R filtar i TP1): +2R, zatvara se 50% pozicije. Ostatak: Chandelier 2 × ATR(14, 15m).
7. Signalni izlaz: dva uzastopna 15m zatvaranja ispod dnevnog VWAP-a → izlaz iz cijele pozicije.

**C2 — mean reversion u rangeu** (režim RANGE). Short (long simetrično):
1. Odbijanje: 15m svijeća zatvori iznad +2σ, a sljedeća zatvori natrag ispod +2σ.
2. Nije "trend dan": do trenutka signala (računaju se samo svijeće do signala) cijena tog dana nije provela više od 6 uzastopnih 15m svijeća iznad +2σ ili ispod −2σ.
3. Ulaz: market nalog odmah nakon svijeće odbijanja.
4. Stop: najviši high zadnjih dviju svijeća + 0,3 × ATR(14, 15m), a najmanje 1 × ATR(14, 15m) od ulaza.
5. Cilj: dnevni VWAP (cijela pozicija), `reduceOnly` limit nalog koji se ažurira na svakoj 15m svijeći jer se VWAP pomiče. R:R filtar se računa prema VWAP-u u trenutku ulaza, s pragom 1,2 (zadano). Obrazloženje: ulaz je ispod +2σ, pa bi sa stopom na +3σ i realnim troškovima prag 1,5 bio matematički gotovo nedostižan.
6. Time stop: 8 svijeća (2 sata) bez zatvaranja na +0,5R → izlaz. C2 nema trailing.
7. Opcionalno: nema C2 ulaza 30 minuta prije i poslije makro događaja s ručne liste u configu (FOMC, CPI…).

U izvještaju za C prikaži koliko je signala uklonio svaki filtar.

### 8.4 Strategija B — funding/basis arbitraža

**Univerzum** (osvježava se dnevno):
- Crypto USDⓈ-M perpetuali koji imaju i spot par (XXXUSDT) na Binanceu.
- 24h volumen perpa ≥ 50 mil. USDT i spota ≥ 10 mil. USDT (config); listani ≥ 60 dana.
- Isključeni: simboli iz A i C, stablecoini, TradFi perpovi, tokeni s oznakom monitoringa ili najavljenim delistingom.

**Izračun:** godišnji funding = funding rate × (24 / interval u satima) × 365, s intervalom po simbolu (sekcija 5).

**Ulaz** (svi uvjeti):
1. Prosjek godišnjeg fundinga u zadnja 72 sata ≥ 25% i zadnji obračun ≥ 15% godišnje (predfiltar).
2. Test troškova (glavni uvjet): očekivani funding za planirano držanje od 14 dana, uz konzervativnu pretpostavku da funding padne na pola 72h prosjeka, ≥ 1,5 × ukupni troškovi obje noge (spot i perp, ulaz i izlaz, slippage).
3. Perp nije ispod spota više od 0,1%.
4. Dubina knjige na oba tržišta dopušta planiranu veličinu uz slippage ≤ 10 bps.

**Izvršenje**
- Kupi spot i shortaj perp u istoj količini baznog coina (zaokruži na zajednički stepSize oba tržišta). Spot fee plaćaj u BNB-u ili kupi količina / (1 − fee), tako da spot količina nakon fee-a odgovara shortu.
- Ulaz u 5 dijelova. U svakom dijelu prvo se izvršava noga na tržištu s manjom likvidnošću, odmah zatim druga. Ako druga noga ne prođe u 5 sekundi → zatvori višak prve. Neto delta mora ostati unutar ±2% nominale pozicije.
- Short noga: isolated, poluga 2x.
- Zaštitni stop short noge: STOP_MARKET (Algo Order, `reduceOnly`, `workingType=MARK_PRICE`) fiksno 20% iznad prosječne ulazne cijene (config), postavljen odmah nakon ulaza (pravilo od 10 sekundi iz sekcije 6) i nikad se ne pomiče dalje od cijene. Ako se okine, bot čim može prodaje spot nogu — količinu uzima iz stvarnog slobodnog balansa, zaokruženu naniže na stepSize — i šalje obavijest (do tada je spot noga nehedgirana).
- Margin: kad cijena naraste 10% iznad ulaza (config; prag mora biti prije stopa), dodaj margin (endpoint za izmjenu isolated margina, npr. `POST /fapi/v1/positionMargin` — provjeri; uz transfer sa spota ako treba) ili smanji obje noge jednako. Obavijest u svakom slučaju.
- Prati `adlQuantile`; na najvišoj razini (4) → smanji poziciju.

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
- Svi nalozi osim ulaza: `reduceOnly`, količina iz stvarne pozicije (sekcija 6). `reduceOnly` izlazi lakše prolaze i kod preopterećenja burze (-1008).
- Stopovi: STOP_MARKET preko Algo Order API-ja (7.2); najviše 3 uvjetna naloga po poziciji.
- Take-profit: `reduceOnly` limit nalog (maker) ili TAKE_PROFIT_MARKET algo nalog (config).
- Prije svakog naloga: provjera filtera simbola, slobodnog margina, risk limita, kočnica i fat-finger limita.
- Market data: futures putanja `/market` za klineove i markPrice, `/public` za depth.
- User data: futures putanja `/private` (listenKey + eventovi uključujući `ALGO_UPDATE`, s obnavljanjem listenKeya); spot preko `userDataStream.subscribe.signature`; uz REST fallback.
- Svaka akcija (signal, namjera ulaza, nalog, izvršenje, promjena stopa, greška) ide u log i u SQLite audit trail.

## 10. Backtest i validacija (bez ovoga nema demo ni live)

**Podaci**
- Perpovi: 4h, 15m i 1m (za C) klineovi te mark price klineovi za okidanje stopova (`markPriceKlines` ili data.binance.vision); spot i perp 1h klineovi za B; povijest fundinga (interval izračunaj iz vremena obračuna). Od 2020. ili od listinga. Spremi lokalno (parquet) i provjeri rupe u podacima.

**Realističnost**
- Bez lookahead biasa: signal na zatvorenoj svijeći, izvršenje na otvaranju sljedeće + slippage; indikatori, VWAP i pomični percentili samo iz prošlih podataka.
- Spajanje vremenskih okvira po vremenu **zatvaranja**: 15m signal smije koristiti samo 4h svijeću čije je zatvaranje ≤ zatvaranju 15m svijeće (spajanje po vremenu otvaranja curi do 3h45m budućnosti).
- Stopovi se okidaju prema mark price klineovima (kao uživo, `MARK_PRICE`); izvršenje uz slippage stopa.
- Ako su stop i cilj oba mogući unutar iste svijeće → pretpostavi da je stop pogođen prvi.
- Limit/post-only nalog smatra se izvršenim tek kad cijena prođe kroz razinu, ne kad je samo dotakne.
- Pragovi u R na zatvaranju svijeće, novi stop od sljedeće svijeće (7, Definicije).
- Fee: taker za market i stop naloge, maker samo za izvršene limit naloge; stope iz configa.
- Slippage: zadano 2 bps (BTC, ETH) i 5 bps (ostali); na stopovima dvostruko.
- Funding: na svaku otvorenu perp poziciju u trenutku svakog obračuna.
- C: zatvaranje u 23:55 UTC izvršava se iz 1m svijeće.
- B: univerzum se gradi point-in-time (volumen, starost listinga i oznake na svaki datum), uključujući kasnije delistane simbole.
- Test protiv lookaheada: promijeni sve podatke nakon trenutka t i provjeri da se signali do trenutka t ne mijenjaju.

**Metrike** (po strategiji samostalno i za cijeli portfelj s risk limitima): neto PnL, CAGR, max drawdown i njegovo trajanje, Sharpe, Sortino, profit factor, win rate, prosječni dobitak i gubitak u R, expectancy u R, broj tradeova, plaćeni fee, funding PnL, najgori dan i mjesec, distribucija R, equity krivulja, broj signala koje je uklonio svaki filtar. Posebno prikaži ekstremne dane (npr. 10. 10. 2025.).

**Varijante** — testiraju se jedna po jedna u odnosu na osnovnu postavku (ne u kombinacijama); uz rezultate prijavi ukupni broj testiranih varijanti. Ništa izvan ove tablice:

| Strategija | Varijante |
|---|---|
| A | početni stop 1,5 / 2,5 / 3 × ATR (osnovno 2); izlaz na 4h zatvaranju ispod Donchian 10 low-a umjesto Chandeliera; breakeven na +1,5R ili bez breakevena; bez time stopa; režim bez ADX uvjeta |
| C1 | post-only limit ulaz na dnevnom VWAP-u (bez potvrde), vrijedi 2 svijeće; breakeven na +1,5R ili bez breakevena |
| C2 | post-only limit ulaz na +2σ sa stopom na +3σ; 50% izlaza na pola puta do VWAP-a; bez breakevena |
| B | bez varijanti |

**Validacija**
- In-sample 2020–2023, out-of-sample (OOS) od 2024. do danas. OOS se ne gleda dok se parametri ne zamrznu. SOLUSDT perp postoji od rujna 2020., pa uz 365 dana zagrijavanja za A njegov in-sample počinje krajem 2021. (odobreno).
- Walk-forward na in-sample dijelu.
- Osjetljivost: rezultat mora biti stabilan i za susjedne vrijednosti parametara, ne samo u jednoj točki.
- Monte Carlo: bootstrap tradeova s ponavljanjem (ne samo promjena redoslijeda), po strategiji, te simulacija portfelja s pravilima prepolovljenja i kill switcha.

**Kriteriji za uključivanje** (`enabled: true`) — na OOS dijelu, nakon svih troškova, sa zadanim rizikom po tradeu:
- A: expectancy > 0, profit factor ≥ 1,3, max drawdown ≤ 10%, najmanje 30 tradeova.
- C1 i C2 (odvojeno): expectancy > 0, profit factor ≥ 1,3, max drawdown ≤ 10%, najmanje 100 tradeova. Uz manje tradeova dokaz nije dovoljan i strategija ostaje isključena.
- B: pozitivan neto prinos nakon troškova, max drawdown ≤ 5% kapitala uloženog u B.
- Portfelj: 95. percentil max drawdowna iz Monte Carla (s pravilima prepolovljenja i kill switcha) < 15%.

Ako strategija padne samo na drawdownu, smiješ predložiti manji rizik po tradeu (to ne mijenja signale) — odluku donosim ja. U svim ostalim slučajevima strategija ostaje isključena, a ti mi javiš rezultat. Ne mijenjaj parametre da bi prošla.

## 11. Monitoring

- Obavijesti (Telegram ili konzola): ulaz, izlaz, pomak stopa, greške, dnevni limit, kočnice, pauza, kill switch.
- Dnevni izvještaj u 00:05 UTC: PnL po strategiji, otvorene pozicije i rizik, funding primitci, fee, odstupanje od backtesta.
- Heartbeat provjerava vanjski watchdog (zaseban proces ili vanjski servis), jer bot koji ne radi ne može sam javiti da ne radi. Ako 10 minuta nema statusa → upozorenje.
- `status` prikazuje pozicije, stopove, otvoreni rizik i stanje limita; `kill` radi kao zaseban proces (sekcija 6).

## 12. Testovi (minimum)

- Unit: veličina pozicije i zaokruživanje na filtre; troškovni i R:R filtar; ATR, EMA, ADX, Donchian; VWAP i σ-bandovi (usporedba s ručnim izračunom); annualizacija fundinga za intervale 1h, 4h i 8h; trailing stop se nikad ne pomiče protiv pozicije; dnevni limit, drawdown pravila, kočnice i limit korelacije; vlasništvo simbola; definicije C1 pullbacka i C2 trend dana na ručno složenim nizovima svijeća; spajanje 4h i 15m po vremenu zatvaranja.
- Lookahead: test s promjenom budućih podataka (sekcija 10).
- Integracijski (demo): postavljanje, zamjena i otkazivanje algo stopa (uključujući -2022 i -2021); restart bota s otvorenom pozicijom (rekoncilijacija); prekid WebSocketa; alarm kad routed stream ne šalje podatke; djelomično izvršenje arbitraže.
- Utrke i sigurnost: stop se okine dok je izlaz po time stopu u tijeku → konačna pozicija mora biti 0, ne obrnuta; ponovljeni ulaz nakon timeouta ne smije udvostručiti poziciju; kill switch otkazuje i naloge koji čekaju; druga instanca se ne može pokrenuti; odbijen nalog, API greške i istek listenKeya — bot nikad ne smije ostati s pozicijom bez stopa.

## 13. Faze rada

- **Faza 0 — analiza i plan:** pregled repozitorija, provjera Binance dokumentacije (sekcija 5), prijedlog arhitekture, otvorena pitanja. Bez pisanja koda. Čekaj odobrenje.
- **Faza 1 — temelji:** struktura, config, exchange adapter (demo), preuzimanje podataka, testovi.
- **Faza 2 — backtest engine i risk modul:** troškovi, funding, izvještaji, Monte Carlo te risk pravila kao čiste funkcije (isti kod kasnije radi uživo); testovi točnosti na ručno izračunatim primjerima.
- **Faza 3 — strategija A** s izlaznim pravilima + backtest izvještaj.
- **Faza 4 — strategija C (VWAP)** + backtest izvještaj.
- **Faza 5 — strategija B** + backtest izvještaj.
- **Faza 6 — izvršenje uživo bez rizika:** order manager, rekoncilijacija, watchdogovi, kill switch; zatim `paper` na live podacima (bez naloga) 1 tjedan, pa `demo` na Binance Demo Tradingu najmanje 4 tjedna, uz usporedbu s backtestom.
- **Faza 7 — live, samo uz moje izričito odobrenje:** `--live` flag i potvrda pri pokretanju, isti limiti kao u demo. Live na Binanceu iz Hrvatske možda neće biti moguć (MiCA); o burzi za Fazu 7 odlučuje se tek kad neka strategija prođe testove. Plan skaliranja:
  - Početak: mali dio planiranog kapitala (`capital_cap` u configu) i rizik po tradeu upola od zadanog (A 0,2%, C 0,1%); B najviše 2 simbola.
  - Raspon za usporedbu: bootstrap iz OOS tradeova, po strategiji, s uzorcima iste duljine kao live zapis.
  - Povećanje na zadani rizik tek nakon najmanje 50 live tradeova (A + C) i 2 mjeseca, ako expectancy nije ispod 5. percentila i drawdown nije iznad 95. percentila tog raspona. Svako daljnje povećanje odlučujem ja; tvrdi maksimum iz sekcije 6 ostaje.
  - Ako je expectancy ispod 5. percentila ili drawdown iznad 95. percentila → rizik se automatski vraća na pola i stiže obavijest; ako se to nastavi još 20 tradeova → strategija se isključuje do analize. Natprosječno dobri rezultati ne mijenjaju rizik automatski.

## 14. Što ne radiš

- Ne uključuješ live bez moje potvrde i ne mijenjaš risk limite sam.
- Ne koristiš LLM/AI za odluke o nalozima — odluke su deterministička pravila koja se mogu backtestirati. AI smije služiti samo za izvještaje i objašnjenja.
- Ne dodaješ strategije, indikatore ni simbole izvan specifikacije bez pitanja.
- Ne skrivaš loše rezultate i ne uljepšavaš backtest.

## 15. Posebno se posveti ulaznoj i izlaznoj strategiji da gubitke svedemo na minimum a dobitke na maximum

Nakon čitanja ove datoteke javi: kako si je razumio (5–10 točaka), što si našao u repozitoriju, što se u Binance dokumentaciji razlikuje od sekcije 5, plan za Fazu 1 i pitanja za mene.

---

## Dodatak A: odluke vlasnika i izmjene nakon Faze 0 (29. 11. 2026.)

**Odluke vlasnika**
1. Kod je u novom paketu `bot/` u repozitoriju `million-x` (grana od `main`); stari `backend/` ostaje netaknut.
2. Integracijske testove, `paper` i `demo` vlasnik pokreće na svom računalu u Hrvatskoj (Docker). Geo-ograničenja se ne zaobilaze (bez VPN-a, servera u drugoj zemlji i sl.).
3. Android aplikacija (`android-bot/`, gradi se preko GitHub Actionsa): bot radi na mobitelu (ugrađeni Python, Chaquopy); na njoj vlasnik testira sve.
4. TIS carry bot se gasi na demo računu tijekom testiranja; bot pri svakom pokretanju provjerava strane pozicije/naloge (sekcija 6).
5. MiCA: prihvaćeno da live na Binanceu iz Hrvatske možda neće biti moguć; exchange sloj je iza sučelja.
6. Strategija A testira se točno po specifikaciji, bez prilagodbi zbog ranijeg istraživanja v2.3; izvještaj je uspoređuje s v2.3 i objašnjava razlike.
7. Pola rizika nakon `restart --reset-peak` traje dok kapital ne naraste 5 % iznad vrijednosti pri restartu (sekcija 6).
8. Time stop vrijedi samo za prvih N svijeća i trajno se isključuje nakon prvog zatvaranja na +0,5R (7.2).
9. `capital_cap` = 5000 USDT za demo; stvarni demo saldo čita se s računa. Telegram obavijesti od početka.

**Tehničke odluke (prijedlozi iz Faze 0, odobreni)**
- -1008 na algo stopu = neuspjeh stopa → zatvaranje `reduceOnly` market nalogom.
- Obrađuju se i `ALGO_UPDATE` i `CONDITIONAL_ORDER_TRIGGER_REJECT`.
- -4045 (najveći broj stopova po simbolu) utvrđuje se testom u demo načinu.
- Univerzum: whitelist `contractType == PERPETUAL` i `underlyingType == COIN` (uz USDT kvotu i status TRADING), provjerena na stvarnom `exchangeInfo` u integracijskom testu.
- Spot potpis: payload se percent-encodira prije potpisivanja (spot changelog 2025-12-17).
- Spot market nalog koji istekne (`EXPIRED`, `expiryReason`, npr. Price Range pravilo) = neuspjeh noge strategije B.
- Vlastiti adapter na httpx i websockets.

**Razlike dokumentacije u odnosu na sekciju 5 (provjereno 28. 11. 2026.)**
- `CONDITIONAL_ORDER_TRIGGER_REJECT`: za USDⓈ-M ukinut 15. 12. 2025., ali ga stranica user data streama i dalje navodi; COIN-M ga je ponovno uveo 27. 11. 2026.
- `closePosition` + `reduceOnly`: stranica algo naloga kaže da se ne šalju zajedno, a greška -4138 kaže suprotno. Bot ne koristi `closePosition`.
- Izuzeće od -1008 (close-position, reduce-only, cancel) navedeno je za `/fapi/v1/order` i `batchOrders`, ne za `algoOrder`.
- Routed putanje (`/public`, `/market`, `/private`) za `demo-fstream.binance.com` nisu dokumentirane; integracijski test ih provjerava i uspoređuje sa starim URL-om.
- `fundingRate` ima polje `rateType` (Regular/Special), income ima tip `SPECIAL_FUNDING_FEE` (TradFi dividende), a `ACCOUNT_UPDATE` ima polje `S` kod `FUNDING_FEE`.
- Spot: filtri `MIN_NOTIONAL`/`NOTIONAL` koriste referentnu cijenu; postoji novi status simbola `CANCEL_ONLY`; Spot Demo Mode nema dokumentiran `/sapi` host (transfer i apiRestrictions – test provjerava).
- Povijest na burzi: `userTrades` 3 mjeseca, `historicalTrades` 1 mjesec, `aggTrades` 48 h.
- data.binance.vision: spot arhive od 2025. imaju vremena u mikrosekundama (bot ih pretvara u ms); funding arhive su samo mjesečne, pa se funding za tekući mjesec dohvaća s REST-a.

---

## Dodatak B: rezultati Faza 2–6 (29. 11. 2026.)

Izvještaji (generirani kodom, brojevi nisu ručno upisani): `docs/reports/strategy_a/`, `docs/reports/strategy_c/`, `docs/reports/strategy_b/`, `docs/reports/portfolio/`. Ponovno generiranje: `mxbot backtest --strategy all --out ../docs/reports`.

| Strategija | Presuda (OOS 2024 →, nakon svih troškova) | Config |
|---|---|---|
| A | **prolazi tijesno**: 175 tradeova, expectancy +0,17R, PF 1,31, max DD 6,4 %, CAGR ≈ 3,9 % | `enabled: true` (demo) |
| C1 | ne prolazi (expectancy < 0, PF < 1,3) | `enabled: false` |
| C2 | ne prolazi (premalo tradeova, expectancy < 0) | `enabled: false` |
| B | ne prolazi: OOS −349 USDT (−4,1 %/god. na kapital za B), max DD 25 % kapitala za B (prag 5 %); in-sample 2020–2023 bio je +11,4 %/god. | `enabled: false` |
| Portfelj | Monte Carlo p95 max DD < 15 % → prolazi | – |

**Najuspješnija: A** (jedina prolazi). Usporedba: `docs/reports/COMPARISON.md`.

**Napomene (iskreno)**
- B je na in-sample dijelu bio dobar (funding 2020–2021), ali na OOS-u ga je pojeo basis. Perp je divergirao od spota oko delistinga i squeezeova, pa se zaštitni stop od 20 % okinuo u 35 od 55 tradeova. U simulaciji B pronađene su i ispravljene dvije greške: provjera stopa gledala je u svijeću koja još traje, a delisting spot para nije se prepoznavao. Obje greške su sada pokrivene testovima.
- A je jedina uključena strategija, a prednost joj je mala: u 5 % Monte Carlo simulacija iste duljine rezultat je gubitak. Demo (najmanje 4 tjedna) i plan skaliranja iz Faze 7 služe upravo da se to provjeri.
- Uz zadane limite ukupni limit otvorenog rizika (2 %) ne može proraditi, jer je limit po smjeru 0,9 %, a 2 × 0,9 < 2. Ostaje kao sigurnosna mreža za slučaj promjene postavki.
- Backtest ne koristi `capital_cap`, tako da se vidi compounding. Live sizing koristi min(kapital, `capital_cap`).
- Filtar likvidnosti iz knjige naloga u backtestu nema podataka i smatra se zadovoljenim. Uživo se provjerava stvarna dubina knjige.

**Faza 6 – izvršenje (implementirano)**
- Runtime `mxbot paper|demo` (`bot/src/mxbot/live/`) koristi iste funkcije signala, izlaza i rizika kao backtest.
- Order manager:
  - namjera ulaza bilježi se u SQLite prije slanja;
  - nalog s izgubljenim odgovorom traži se na burzi, a ne šalje ponovno;
  - stop mora biti na burzi u roku od 10 s, inače se pozicija zatvara; isto vrijedi za greške -2021 i -1008 na stopu;
  - stop se mijenja tako da se postavi novi pa otkaže stari, a ako Binance odbije drugi stop (-2022), prvo se otkaže stari;
  - svi izlazi su `reduceOnly` s količinom pročitanom s burze;
  - kad pozicija padne na 0, otkazuju se svi preostali nalozi i to se provjerava.
- Rekoncilijacija se radi pri pokretanju, svakih 5 minuta i na svaki user-data event.
- Watchdog svježine podataka (60 s): zakašnjela svijeća dopunjava se s REST-a.
- Prije trgovanja mora stvarno stići user-data event; dokazuje ga `ACCOUNT_CONFIG_UPDATE` nakon postavljanja poluge.
- Kočnice: najviše 30 naloga u minuti, 2 ulaza dnevno po simbolu za A i ograničenje fee-a; tu su i dnevni limit, niz gubitaka, drawdown pravila i kill switch (u botu i kao zaseban proces `mxbot kill`).
- Ostale naredbe: `status`, `cashflow`, `restart --reset-peak`; vanjski heartbeat `watchdog`; dnevni izvještaj u 00:05 UTC.
- Android aplikacija ima karticu „Bot“: paper ili demo 24/7 u foreground servisu, status i KILL.
- C i B nemaju live izvršenje jer nisu prošle validaciju; runtime se odbija pokrenuti ako su uključene.

**Što ostaje vlasniku:** integracijski test na demo računu, zatim paper 1 tjedan i demo najmanje 4 tjedna (Docker ili Android). Faza 7 (live) i dalje traži izričito odobrenje, kao i odluku o burzi.
