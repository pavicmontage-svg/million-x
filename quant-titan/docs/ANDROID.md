# Android app

The APK contains the **entire platform**: Python 3.10 (Chaquopy), numpy 1.23.3, scipy 1.8.1, pandas 2.1.3,
statsmodels 0.14.5, cryptography 42.0.8, pydantic 1.10, Starlette/uvicorn — exactly the versions the CI test job
`tests (Python 3.10, exact APK library versions)` runs the full suite against. These are the newest mutually
compatible Android builds in the Chaquopy repository (scipy 1.8.1 requires numpy < 1.25; pydantic v2 has no
Android build, hence the v1 API).

* `EngineService` — foreground service (special use), partial wake lock, START_STICKY, restart after reboot and
  app update, status notification, and Android notifications for trades, stops, breakers, emergency stops,
  pending approvals and failures.
* `MainActivity` — WebView showing the dashboard from `http://127.0.0.1:<port>` with the device token; links to
  other hosts open in the browser; Back keeps the engine running.
* Python entry: `quanttitan/android_entry.py`.

## Install / update
GitHub → **Releases → Quant Titan (latest build)** → download the APK on the phone → install. Builds are signed
with a CI key kept in the Actions cache so updates install over the previous version. For a permanent signing key,
add repository secrets `QT_KEYSTORE_B64` (base64 of a .jks), `QT_KEYSTORE_PASSWORD`, `QT_KEY_ALIAS`,
`QT_KEY_PASSWORD`. If the signature changes (e.g. cache expired), uninstall the old app first (this deletes its data).

## Phone settings for 24/7 operation
Settings → Apps → Quant Titan → Battery → **Unrestricted**; allow notifications. Keep the phone charging and on a
reliable network. A phone is not a data centre: network changes, OS updates and battery management can interrupt
the engine — exchange-resident stops protect open positions meanwhile.

## Connectivity
Market data comes from `fapi.binance.com` (or the testnet). If Binance is not reachable from your location/network,
the runtime shows "Runtime is stopped"; use paper replay or the research lab (data.binance.vision) instead. See
LIMITATIONS.md regarding EEA availability.

## AI assistant: Gemini and on-device Gemma
Page **AI asistent** (menu → Intelligence).

* **Gemma on the phone (private, offline):** tap *Odaberi .litertlm datoteku* and pick your model (e.g. Gemma 4 E2B
  `.litertlm`). The app copies it into its private storage (it needs the size of the file plus 300 MB free) and runs it with
  Google's LiteRT-LM runtime (`com.google.ai.edge.litertlm:litertlm-android:0.20.1`). Choose `local_backend` = `gpu` to try
  GPU acceleration; if the phone's GPU is not supported the app falls back to the CPU automatically. The model is freed from
  memory after `local_idle_unload_min` minutes without use — except while the AI supervisor is on, when it stays loaded.
  Nothing leaves the phone.
* **Gemini (Google cloud):** paste an API key from aistudio.google.com; it is stored encrypted and sent only in the
  `x-goog-api-key` header. `gemini_model = auto` picks the newest stable Flash model; *Popis modela* lets you choose another.
  A compact summary of the bot's state is sent to Google with each question.
* `provider = auto` uses Gemma when a model is imported, otherwise Gemini.

What the AI may do: explain decisions, trades and research results in Croatian, answer questions grounded in the bot's real
state, write a daily summary. Optional `review_mode`: `advisory` adds the AI's comment to each approved trade; `veto_only` lets
the AI **stop** a trade the Risk Manager already approved. The AI can never open a trade, loosen a risk limit or change
settings; if it is unavailable or answers ambiguously, the system's decision stands.

**AI nadzor (continuous supervision, on by default — `supervisor`, `supervisor_interval_min`).** While the runtime is
running, a background task keeps the on-device model loaded (and reloads it after a restart or reboot) and reviews the
bot's real state every `supervisor_interval_min` minutes (default 15), plus within about a minute after every trade opened
or closed, circuit breaker or AI veto. Each review is a short note — OK / PAŽNJA / UPOZORENJE, a summary and up to four
points — shown on the AI page and the Overview. An UPOZORENJE raises an `ai_warning` alert, which becomes a phone
notification (at most once an hour for the same warning). Hard facts (an active circuit breaker, a loss limit ≥ 80 % used,
a losing streak near the limit) set a minimum level the model cannot downgrade. When nothing has changed the model is not
called again until an hourly heartbeat, to save battery and API quota. Supervision only observes; it has no way to trade
or change settings, and its failure never affects trading. It runs after the fact, so it does not delay entries the way
`review_mode` does. Keeping Gemma 4 E2B loaded uses about 2.5 GB of RAM and some battery for each review.
