# Telegram obavijesti – postavljanje (5 minuta)

Bot šalje obavijesti o ulazima, izlazima, pomaku stopa, greškama, dnevnom limitu, kočnicama, pauzi i kill switchu.

## 1. Napravi Telegram bota

1. U Telegramu otvori razgovor s **@BotFather** (provjeri da ima plavu kvačicu).
2. Pošalji `/newbot`.
3. Upiši ime bota, npr. `MILLION-X obavijesti`.
4. Upiši korisničko ime koje mora završavati na `bot`, npr. `millionx_pavic_bot`.
5. BotFather vrati **token** oblika `123456789:AA...`. Token je tajna: tko ga ima, može slati poruke u ime tvog bota.

## 2. Upiši token

- **Docker na računalu**: u `bot/.env` upiši `TELEGRAM_BOT_TOKEN=123456789:AA...`.
- **Android aplikacija**: *Postavke → Telegram → Token*. Aplikacija ga sprema šifrirano (Android Keystore).

## 3. Pronađi svoj chat ID

1. U Telegramu otvori svog novog bota i pošalji mu `/start`.
2. Pokreni jedno od ovoga:
   - Docker: `docker compose run --rm mxbot telegram-test --find-chat-id`
   - Aplikacija: *Postavke → Telegram → Pronađi chat ID*.
3. Ispiše se redak `TELEGRAM_CHAT_ID=987654321`. Taj broj upiši u `.env` ili u aplikaciju.

## 4. Provjera

- Docker: `docker compose run --rm mxbot telegram-test`
- Aplikacija: *Postavke → Telegram → Pošalji probnu poruku*

Trebala bi stići poruka „Test poruka: Telegram obavijesti rade. ✅“.

## Sigurnost

- Token se nikad ne ispisuje u logovima. Logovi ga zamjenjuju s `***`.
- Ako token procuri: u @BotFather pošalji `/revoke`, izaberi bota i upiši novi token.
- Obavijesti nikad ne sadrže API ključeve.
