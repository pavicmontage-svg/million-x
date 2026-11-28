# MILLION-X Bot – Android aplikacija

Bot (Python paket `bot/src/mxbot`) radi **na mobitelu**, ugrađen u aplikaciju preko Chaquopyja. Aplikacija je odvojena od stare MillionX aplikacije (`android/`): ima drugi paket (`com.millionx.bot`), pa se obje mogu instalirati istovremeno.

## Instalacija na mobitel

1. Na mobitelu otvori GitHub → `pavicmontage-svg/million-x` → **Releases** i uzmi najnoviji *MILLION-X Bot Android #N*.
2. Preuzmi `MillionX-Bot.apk` i otvori ga. Kad Android pita, dopusti instalaciju iz tog izvora.
3. Pokreni aplikaciju i dopusti obavijesti. Obavijest se prikazuje dok traje neki posao, npr. integracijski test.

## Što aplikacija radi (Faza 1)

| Kartica | Funkcije |
|---|---|
| **Status** | *Provjeri okruženje*: ugrađeni Python, biblioteke, potpis i vremenska zona, bez spajanja na Binance. *Provjeri račun*: strane pozicije i nalozi te saldo, samo čitanje. |
| **Testovi** | Integracijski test na Binance **DEMO** računu, isti kao u Dockeru. Testovi naloga traže potvrdu upisom `DEMO`. Tu su još live log, rezultati po provjerama i *Podijeli izvještaj*. |
| **Podaci** | Probno preuzimanje povijesnih podataka s data.binance.vision, s provjerom checksuma i rupa. |
| **Postavke** | Demo API ključ i Telegram (spremaju se šifrirano u Android Keystore). *Pronađi chat ID* i *Probna poruka*. |

Strategije i trgovanje dolaze u kasnijim fazama. Live je zaključan.

## Sigurnost

- Ključevi su šifrirani AES-256-GCM ključem koji nikad ne izlazi iz Android Keystorea. Isključeni su iz backupa i prijenosa na drugi uređaj.
- Pythonu se predaju samo u memoriji. Logovi ih zamjenjuju s `***`.
- Aplikacija dopušta samo HTTPS.

## Potpis aplikacije (da nadogradnje ne traže deinstalaciju)

Bez tvog ključa CI potpisuje APK privremenim debug ključem. Svaki build tada može imati drugi ključ, pa za novu verziju možda treba deinstalirati staru i ponovno upisati API ključ.

Ako želiš stalni ključ, napravi ga jednom na svom računalu (Docker, bez instalacije Jave):

```bash
docker run --rm -it -v "$PWD:/k" -w /k eclipse-temurin:17 \
  keytool -genkeypair -v -keystore mxbot.jks -alias mxbot -keyalg RSA -keysize 4096 -validity 10000
```

Zatim u GitHubu otvori *Settings → Secrets and variables → Actions* i dodaj:

| Secret | Vrijednost |
|---|---|
| `MXBOT_KEYSTORE_B64` | base64 datoteke `mxbot.jks` (PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("mxbot.jks"))`, Linux: `base64 -w0 mxbot.jks`) |
| `MXBOT_KEYSTORE_PASSWORD` | lozinka keystorea |
| `MXBOT_KEY_ALIAS` | `mxbot` |
| `MXBOT_KEY_PASSWORD` | lozinka ključa |

`mxbot.jks` čuvaj izvan gita. Bez njega se aplikacija ne može nadograditi.

## Build lokalno

```bash
cd android-bot
echo "sdk.dir=/put/do/android-sdk" > local.properties
./gradlew assembleDebug      # app/build/outputs/apk/debug/app-debug.apk
```
