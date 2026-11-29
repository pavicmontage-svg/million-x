package com.millionx.bot

import android.Manifest
import android.content.Context
import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject

private val Green = Color(0xFF00E0A4)
private val Red = Color(0xFFFF5C5C)
private val Amber = Color(0xFFFFC145)
private val Muted = Color(0xFF8A94A6)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = Green, background = Color(0xFF0B1220),
                surface = Color(0xFF111A2E))) {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) { App() }
            }
        }
    }
}

private enum class Tab(val title: String) { STATUS("Status"), BOT("Bot"), TESTS("Testovi"), DATA("Podaci"), SETTINGS("Postavke") }

@Composable
private fun App() {
    val notifPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) { notifPerm.launch(Manifest.permission.POST_NOTIFICATIONS) }
    var tab by rememberSaveable { mutableStateOf(Tab.STATUS) }
    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        bottomBar = {
            NavigationBar {
                Tab.entries.forEach { t ->
                    NavigationBarItem(
                        selected = tab == t, onClick = { tab = t }, label = { Text(t.title) },
                        icon = {
                            Icon(
                                when (t) {
                                    Tab.STATUS -> Icons.Filled.Dashboard
                                    Tab.BOT -> Icons.Filled.PlayCircle
                                    Tab.TESTS -> Icons.Filled.Science
                                    Tab.DATA -> Icons.Filled.Storage
                                    Tab.SETTINGS -> Icons.Filled.Settings
                                }, null
                            )
                        })
                }
            }
        }
    ) { pad ->
        Column(
            Modifier.padding(pad).padding(horizontal = 16.dp).fillMaxSize().verticalScroll(rememberScrollState())
        ) {
            Spacer(Modifier.height(12.dp))
            Text("MILLION-X Bot", fontSize = 22.sp, fontWeight = FontWeight.Bold)
            Text("v0.3.1 · strategija A · paper / Binance DEMO · live zaključan", color = Muted, fontSize = 13.sp)
            Spacer(Modifier.height(12.dp))
            when (tab) {
                Tab.STATUS -> StatusScreen()
                Tab.BOT -> BotScreen()
                Tab.TESTS -> TestsScreen()
                Tab.DATA -> DataScreen()
                Tab.SETTINGS -> SettingsScreen()
            }
            Spacer(Modifier.height(24.dp))
        }
    }
}

// ---- shared pieces -----------------------------------------------------------------

@Composable
private fun jobUi() = JobState.ui.collectAsStateWithLifecycle().value

@Composable
private fun RunButton(job: String, text: String, args: () -> String = { "{}" }, enabled: Boolean = true,
                      before: (() -> Boolean)? = null) {
    val ctx = LocalContext.current
    val ui = jobUi()
    Button(
        onClick = { if (before?.invoke() != false) JobService.start(ctx, job, args()) },
        enabled = enabled && !ui.running, modifier = Modifier.fillMaxWidth()
    ) { Text(if (ui.running && ui.job == job) "Radi…" else text) }
}

@Composable
private fun Card(content: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(vertical = 6.dp)
            .background(MaterialTheme.colorScheme.surface, MaterialTheme.shapes.medium).padding(12.dp),
        content = content
    )
}

@Composable
private fun LiveLog(job: String) {
    val ctx = LocalContext.current
    val ui = jobUi()
    var text by remember { mutableStateOf("") }
    LaunchedEffect(ui.running, ui.job) {
        while (true) {
            val f = JobService.logFile(ctx)
            text = if (f.exists()) f.readLines().takeLast(150).joinToString("\n") else ""
            if (!ui.running) break
            delay(700)
        }
    }
    if (text.isNotBlank() && ui.job == job) {
        Card {
            Text("Log", fontWeight = FontWeight.SemiBold)
            Box(Modifier.horizontalScroll(rememberScrollState())) {
                Text(text, fontFamily = FontFamily.Monospace, fontSize = 11.sp, color = Muted)
            }
        }
    }
}

@Composable
private fun ErrorOf(r: JSONObject?) {
    if (r != null && !r.optBoolean("ok", false)) {
        Card { Text("Greška: " + r.optString("error"), color = Red) }
    }
}

private fun share(ctx: Context, title: String, text: String) {
    val i = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_SUBJECT, title)
        .putExtra(Intent.EXTRA_TEXT, text)
    ctx.startActivity(Intent.createChooser(i, title))
}

private fun fmtPct(o: JSONObject, k: String) = if (o.isNull(k)) "–" else "%.2f %%".format(o.optDouble(k))
private fun fmtNum(o: JSONObject, k: String) = if (o.isNull(k)) "–" else "%.2f".format(o.optDouble(k))

private fun statusColor(s: String) = when (s) {
    "PASS" -> Green; "FAIL" -> Red; "WARN" -> Amber; else -> Muted
}

// ---- Status ----------------------------------------------------------------------------

@Composable
private fun StatusScreen() {
    val ui = jobUi()
    val store = SecureStore(LocalContext.current)
    Card {
        Text("Okruženje", fontWeight = FontWeight.SemiBold)
        Text("Provjerava ugrađeni Python i biblioteke (bez spajanja na Binance).", color = Muted, fontSize = 13.sp)
        Spacer(Modifier.height(8.dp))
        RunButton("selftest", "Provjeri okruženje")
        ui.results["selftest"]?.optJSONObject("checks")?.let { c ->
            Spacer(Modifier.height(8.dp))
            c.keys().forEach { k -> Text("$k: ${c.get(k)}", fontSize = 13.sp, fontFamily = FontFamily.Monospace) }
        }
        ErrorOf(ui.results["selftest"])
    }
    Card {
        Text("Provjera računa (samo čitanje)", fontWeight = FontWeight.SemiBold)
        Text(
            "Ako na demo računu postoje pozicije ili nalozi koje bot nije otvorio, bot ne trguje i šalje upozorenje.",
            color = Muted, fontSize = 13.sp
        )
        Spacer(Modifier.height(8.dp))
        RunButton("preflight", "Provjeri račun", enabled = store.has(SecureStore.DEMO_KEY))
        if (!store.has(SecureStore.DEMO_KEY)) Text("Prvo upiši demo API ključ u Postavkama.", color = Amber)
        ui.results["preflight"]?.let { r ->
            if (r.optBoolean("ok")) {
                Spacer(Modifier.height(8.dp))
                Text("USDT margin balance: ${r.optString("usdt_margin_balance")}")
                Text(r.optString("summary"), color = if (r.optBoolean("clean")) Green else Red)
            }
        }
        ErrorOf(ui.results["preflight"])
    }
    LiveLog("preflight")
}

// ---- Tests -----------------------------------------------------------------------------

@Composable
private fun TestsScreen() {
    val ctx = LocalContext.current
    val ui = jobUi()
    val store = SecureStore(ctx)
    var orders by rememberSaveable { mutableStateOf(false) }
    var spot by rememberSaveable { mutableStateOf(false) }
    var transfer by rememberSaveable { mutableStateOf(false) }
    var apply by rememberSaveable { mutableStateOf(false) }
    var symbol by rememberSaveable { mutableStateOf("BTCUSDT") }
    var confirm by remember { mutableStateOf(false) }
    var typed by remember { mutableStateOf("") }

    fun args() = JSONObject().put(
        "options", JSONObject().put("orders", orders).put("spot_orders", spot).put("transfer", transfer)
            .put("apply_settings", apply).put("symbol", symbol.trim().uppercase())
    ).toString()

    Card {
        Text("Integracijski test (Binance DEMO)", fontWeight = FontWeight.SemiBold)
        Text("Bez kvačica: samo čitanje (povezivanje, simboli, račun, WebSocket).", color = Muted, fontSize = 13.sp)
        Check("Test futures naloga i stopova (mala pozicija, sve se zatvara)", orders) { orders = it }
        Check("Spot kupnja + prodaja (~8 USDT)", spot) { spot = it }
        Check("Transfer 1 USDT spot ↔ futures", transfer) { transfer = it }
        Check("Postavi one-way i single-asset način (samo bez pozicija)", apply) { apply = it }
        OutlinedTextField(symbol, { symbol = it }, label = { Text("Simbol za test naloga") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        Spacer(Modifier.height(8.dp))
        RunButton("integration", "Pokreni test", ::args, enabled = store.has(SecureStore.DEMO_KEY)) {
            if (orders || spot || transfer || apply) { confirm = true; false } else true
        }
        if (ui.running && ui.job == "integration") {
            OutlinedButton(onClick = { JobService.requestCancel(ctx) }, modifier = Modifier.fillMaxWidth()) {
                Text("Zaustavi (čišćenje se i dalje izvrši)")
            }
        }
    }
    if (confirm) {
        AlertDialog(
            onDismissRequest = { confirm = false },
            title = { Text("Nalozi na DEMO računu") },
            text = {
                Column {
                    Text("Test će na DEMO računu otvoriti i zatvoriti male pozicije/naloge ($symbol, ~115 USDT, 3x). Upiši DEMO za potvrdu.")
                    OutlinedTextField(typed, { typed = it }, singleLine = true)
                }
            },
            confirmButton = {
                TextButton(enabled = typed.trim() == "DEMO", onClick = {
                    confirm = false; typed = ""; JobService.start(ctx, "integration", args())
                }) { Text("Pokreni") }
            },
            dismissButton = { TextButton(onClick = { confirm = false }) { Text("Odustani") } }
        )
    }
    LiveLog("integration")
    ui.results["integration"]?.let { r ->
        ErrorOf(r)
        val rep = r.optJSONObject("report") ?: return@let
        Card {
            val ok = rep.optBoolean("ok")
            Text(if (ok) "USPJEH" else "IMA GREŠAKA", color = if (ok) Green else Red, fontWeight = FontWeight.Bold)
            Text("Rezultati: ${rep.optJSONObject("counts")}", color = Muted)
            if (rep.optString("aborted").isNotEmpty()) Text("Prekinuto: ${rep.optString("aborted")}", color = Red)
            Spacer(Modifier.height(6.dp))
            Button(onClick = { share(ctx, "MILLION-X integracijski test", r.optString("markdown")) },
                modifier = Modifier.fillMaxWidth()) { Text("Podijeli izvještaj") }
        }
        val checks: JSONArray = rep.optJSONArray("checks") ?: JSONArray()
        var section = ""
        for (i in 0 until checks.length()) {
            val c = checks.getJSONObject(i)
            if (c.optString("section") != section) {
                section = c.optString("section")
                Text(section, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 10.dp))
            }
            Row(Modifier.padding(vertical = 3.dp)) {
                Text(c.optString("status"), color = statusColor(c.optString("status")), fontSize = 12.sp,
                    fontWeight = FontWeight.Bold, modifier = Modifier.width(44.dp))
                Column {
                    Text(c.optString("name"), fontSize = 13.sp)
                    if (c.optString("detail").isNotEmpty())
                        Text(c.optString("detail"), fontSize = 12.sp, color = Muted)
                }
            }
        }
    }
}

@Composable
private fun Check(text: String, value: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Checkbox(value, onChange)
        Text(text, fontSize = 14.sp)
    }
}

// ---- Data ------------------------------------------------------------------------------

@Composable
private fun DataScreen() {
    val ui = jobUi()
    var months by rememberSaveable { mutableStateOf("3") }
    Card {
        Text("Povijesni podaci (data.binance.vision)", fontWeight = FontWeight.SemiBold)
        Text("Probno preuzimanje BTCUSDT 4h svijeća, mark price i fundinga, s provjerom checksuma i rupa.",
            color = Muted, fontSize = 13.sp)
        OutlinedTextField(months, { months = it.filter(Char::isDigit).take(2) }, label = { Text("Mjeseci") },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), singleLine = true)
        Spacer(Modifier.height(8.dp))
        RunButton("download_sample", "Preuzmi", { JSONObject().put("months", months.toIntOrNull() ?: 3).toString() })
    }
    LiveLog("download_sample")
    ui.results["download_sample"]?.let { r ->
        ErrorOf(r)
        val ds = r.optJSONArray("datasets") ?: return@let
        Card {
            for (i in 0 until ds.length()) {
                val d = ds.getJSONObject(i)
                Text(d.optString("dataset"), fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                Text("redaka ${d.optInt("rows")}, rupa ${d.optInt("gap_count")}, " +
                        "checksum greške ${d.optJSONArray("checksum_failures")?.length() ?: 0}",
                    color = Muted, fontSize = 12.sp)
            }
        }
    }
}

// ---- Settings ---------------------------------------------------------------------------

@Composable
private fun SettingsScreen() {
    val ctx = LocalContext.current
    val store = remember { SecureStore(ctx) }
    val ui = jobUi()
    val values = remember { mutableStateMapOf<String, String>().apply { SecureStore.NAMES.forEach { put(it, store.get(it)) } } }
    var saved by remember { mutableStateOf(false) }

    Card {
        Text("Binance DEMO API ključ", fontWeight = FontWeight.SemiBold)
        Text("Napravi ga u Binance Demo Trading → API Management. Nikad ne uključuj pravo povlačenja (withdrawals).",
            color = Muted, fontSize = 13.sp)
        Secret("API key", SecureStore.DEMO_KEY, values)
        Secret("API secret", SecureStore.DEMO_SECRET, values)
        Text("Opcionalno: zaseban spot demo ključ", color = Muted, fontSize = 12.sp)
        Secret("Spot API key", SecureStore.SPOT_KEY, values)
        Secret("Spot API secret", SecureStore.SPOT_SECRET, values)
    }
    Card {
        Text("Telegram obavijesti", fontWeight = FontWeight.SemiBold)
        Text("@BotFather → /newbot → token. Zatim pošalji botu /start i pritisni Pronađi chat ID.",
            color = Muted, fontSize = 13.sp)
        Secret("Bot token", SecureStore.TG_TOKEN, values)
        OutlinedTextField(values[SecureStore.TG_CHAT] ?: "", { values[SecureStore.TG_CHAT] = it.trim() },
            label = { Text("Chat ID") }, singleLine = true, modifier = Modifier.fillMaxWidth())
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = {
                values.forEach { (k, v) -> store.put(k, v) }
                JobService.start(ctx, "telegram_test", JSONObject().put("find_chat_id", true).toString())
            }, enabled = !ui.running) { Text("Pronađi chat ID") }
            OutlinedButton(onClick = {
                values.forEach { (k, v) -> store.put(k, v) }
                JobService.start(ctx, "telegram_test")
            }, enabled = !ui.running) { Text("Probna poruka") }
        }
        ui.results["telegram_test"]?.let { r ->
            ErrorOf(r)
            r.optJSONArray("chat_ids")?.let { ids ->
                if (ids.length() == 0) Text("Nema poruka botu – pošalji mu /start pa pokušaj ponovno.", color = Amber)
                for (i in 0 until ids.length()) {
                    val o = ids.getJSONObject(i)
                    TextButton(onClick = { values[SecureStore.TG_CHAT] = o.optString("id") }) {
                        Text("Koristi ${o.optString("id")} (${o.optString("name")})")
                    }
                }
            }
            if (r.optBoolean("sent")) Text("Poruka poslana ✅", color = Green)
        }
    }
    Button(onClick = { values.forEach { (k, v) -> store.put(k, v) }; saved = true },
        modifier = Modifier.fillMaxWidth()) { Text("Spremi (šifrirano na uređaju)") }
    if (saved) Text("Spremljeno.", color = Green)
    Card {
        Text("Kapital (capital_cap): 5000 USDT · rizik A 0,4 % · C 0,2 % · poluga ≤ 3x", fontSize = 13.sp)
        Text("Risk postavke mijenja samo vlasnik (config). Live trgovanje je zaključano do Faze 7.",
            color = Muted, fontSize = 12.sp)
    }
}

@Composable
private fun Secret(label: String, name: String, values: MutableMap<String, String>) {
    OutlinedTextField(
        values[name] ?: "", { values[name] = it.trim() }, label = { Text(label) }, singleLine = true,
        visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth()
    )
}


// ---- Bot (24/7) -----------------------------------------------------------------------------

@Composable
private fun BotScreen() {
    val ctx = LocalContext.current
    val running = BotService.running.collectAsStateWithLifecycle().value
    val last = BotService.lastResult.collectAsStateWithLifecycle().value
    val ui = jobUi()
    val store = SecureStore(ctx)
    var mode by rememberSaveable { mutableStateOf("paper") }
    var confirmKill by remember { mutableStateOf(false) }
    LaunchedEffect(running) {
        while (true) {
            if (!ui.running) JobService.start(ctx, "status")
            delay(30_000)
        }
    }
    Card {
        Text("Trgovački bot", fontWeight = FontWeight.SemiBold)
        Text("Uključena je samo strategija A (prošla validaciju). B i C nisu prošle i isključene su.",
            color = Muted, fontSize = 13.sp)
        Text(if (running != null) "RADI: ${BotService.label(running)}" else "Zaustavljen",
            color = if (running != null) Green else Muted, fontWeight = FontWeight.Bold)
        if (running == null) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                RadioButton(mode == "paper", { mode = "paper" }); Text("Paper (signali, bez naloga)")
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                RadioButton(mode == "demo", { mode = "demo" }, enabled = store.has(SecureStore.DEMO_KEY))
                Text("Demo (Binance Demo Trading)")
            }
            Button(onClick = { BotService.start(ctx, mode) }, modifier = Modifier.fillMaxWidth()) { Text("Pokreni") }
        } else {
            OutlinedButton(onClick = { BotService.stop(ctx) }, modifier = Modifier.fillMaxWidth()) {
                Text("Zaustavi (pozicije ostaju zaštićene stopovima na burzi)")
            }
        }
        Spacer(Modifier.height(6.dp))
        Button(onClick = { confirmKill = true }, colors = ButtonDefaults.buttonColors(containerColor = Red),
            modifier = Modifier.fillMaxWidth()) { Text("KILL: otkaži sve i zatvori sve pozicije") }
        last?.let { if (!JSONObject(it).optBoolean("ok", true)) Text("Bot se zaustavio: " + JSONObject(it).optString("error"), color = Red) }
    }
    if (confirmKill) {
        AlertDialog(onDismissRequest = { confirmKill = false }, title = { Text("Kill switch") },
            text = { Text("Otkazuje sve naloge, zatvara sve pozicije reduceOnly nalozima i zaustavlja bota. Ponovno pokretanje samo uz restart --reset-peak.") },
            confirmButton = { TextButton(onClick = { confirmKill = false; JobService.start(ctx, "kill") }) { Text("KILL") } },
            dismissButton = { TextButton(onClick = { confirmKill = false }) { Text("Odustani") } })
    }
    ui.results["kill"]?.let { r -> Card { Text("Kill: " + (r.optJSONObject("report")?.toString() ?: r.optString("error")), fontSize = 12.sp) } }
    ui.results["status"]?.let { r ->
        for (m in listOf("demo", "paper")) {
            val o = r.optJSONObject(m) ?: continue
            val st = o.optJSONObject("status") ?: continue
            Card {
                Text(m.uppercase(), fontWeight = FontWeight.SemiBold)
                Text("Heartbeat prije ${o.optDouble("heartbeat_age_s").toInt()} s · podaci ${if (st.optBoolean("data_ok")) "OK" else "NISU svježi"}",
                    fontSize = 13.sp)
                if (!st.isNull("blocked")) Text("Blokirano: ${st.optString("blocked")}", color = Amber, fontSize = 13.sp)
                val g = st.optJSONObject("governor")
                if (g != null) Text("Vrh ${"%.2f".format(g.optDouble("peak"))} · dnevni limit ${g.optBoolean("daily_blocked")} · pola rizika ${g.optBoolean("half_risk")} · kill ${g.optBoolean("killed")}", fontSize = 12.sp, color = Muted)
                val ps = st.optJSONArray("positions") ?: JSONArray()
                for (i in 0 until ps.length()) {
                    val p = ps.getJSONObject(i)
                    Text("${p.optString("strategy")} ${p.optString("symbol")} ${if (p.optInt("side") > 0) "LONG" else "SHORT"} ${p.optDouble("qty")} @ ${p.optDouble("entry_price")} · stop ${p.optDouble("stop")}", fontSize = 13.sp)
                }
                if (ps.length() == 0) Text("Nema otvorenih pozicija.", color = Muted, fontSize = 13.sp)
                Text("Zatvorenih tradeova: ${o.optInt("n_trades")} · PnL ${"%.2f".format(o.optDouble("pnl"))} USDT" +
                        (if (!o.isNull("avg_r")) " · prosj. R ${"%.2f".format(o.optDouble("avg_r"))}" else ""), fontSize = 13.sp)
                if (st.optString("market_data").isNotEmpty())
                    Text("Tržišni podaci: ${st.optString("market_data")}", fontSize = 12.sp, color = Muted)
            }
            val watch = st.optJSONObject("watch")
            if (watch != null && watch.length() > 0) Card {
                Text("Što bot prati (strategija A, 4h)", fontWeight = FontWeight.SemiBold)
                Text("Long ulaz: zatvaranje 4h svijeće iznad Donchian high uz režim TREND gore, volumen ≥ 1,2× i ATR ispod 90. percentila (short simetrično).",
                    color = Muted, fontSize = 12.sp)
                for (sym in watch.keys()) {
                    val w = watch.getJSONObject(sym)
                    val nextClose = java.text.SimpleDateFormat("dd.MM. HH:mm", java.util.Locale.ROOT).format(java.util.Date(w.optLong("next_close")))
                    Text("$sym · ${"%.6g".format(w.optDouble("close"))} · ${w.optString("regime")}", fontWeight = FontWeight.SemiBold, fontSize = 13.sp,
                        modifier = Modifier.padding(top = 6.dp))
                    Text("do long proboja ${fmtPct(w, "to_long_breakout_pct")} · do short proboja ${fmtPct(w, "to_short_breakout_pct")} · " +
                            "volumen ${fmtNum(w, "volume_ratio")}× · ATR pct ${fmtNum(w, "atr_percentile")} · sljedeće zatvaranje $nextClose",
                        fontSize = 12.sp, color = Muted)
                }
            }
            val sigs = o.optJSONArray("signals")
            if (sigs != null && sigs.length() > 0) Card {
                Text("Zadnji signali", fontWeight = FontWeight.SemiBold)
                for (i in 0 until sigs.length()) {
                    val g = sigs.getJSONObject(i)
                    val ts = java.text.SimpleDateFormat("dd.MM. HH:mm", java.util.Locale.ROOT).format(java.util.Date(g.optLong("ts")))
                    val blocked = if (g.isNull("blocked")) "OTVOREN" else "nije otvoren: ${g.optString("blocked")}"
                    Text("$ts ${g.optString("symbol")} ${if (g.optInt("side") > 0) "LONG" else "SHORT"} @ ${"%.6g".format(g.optDouble("price"))} – $blocked",
                        fontSize = 12.sp, color = if (g.isNull("blocked")) Green else Muted)
                }
            }
        }
    }
}
