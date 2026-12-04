package com.millionx.regime

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.Menu
import android.view.MenuItem
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.ScrollView
import android.widget.TextView

class MainActivity : Activity() {

    private val handler = Handler(Looper.getMainLooper())
    private var web: WebView? = null
    private var status: TextView? = null
    private var loadedUrl = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        if (Prefs(this).configured) startBotAndShow(false) else showSetup()
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun field(parent: LinearLayout, label: String, value: String, password: Boolean = false,
                      number: Boolean = false): EditText {
        parent.addView(TextView(this).apply {
            text = label
            setPadding(0, dp(14), 0, dp(2))
        })
        return EditText(this).apply {
            setText(value)
            isSingleLine = true
            inputType = when {
                password -> InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                number -> InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
                else -> InputType.TYPE_CLASS_TEXT
            }
            parent.addView(this, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        }
    }

    private fun showSetup() {
        handler.removeCallbacksAndMessages(null)
        web = null
        val p = Prefs(this)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(16), dp(20), dp(32))
        }
        box.addView(TextView(this).apply {
            text = "Postavke bota"
            textSize = 22f
            setTextColor(Color.parseColor("#18212B"))
        })
        box.addView(TextView(this).apply {
            text = "Paper = simulacija bez ključeva. Demo = Binance Demo Trading račun (demo API ključevi). " +
                "Live (pravi novac) nije dostupan u aplikaciji."
            setPadding(0, dp(6), 0, dp(6))
        })
        val group = RadioGroup(this)
        val paper = RadioButton(this).apply { text = "Paper (simulacija)"; id = 101 }
        val demo = RadioButton(this).apply { text = "Demo (Binance Demo Trading)"; id = 102 }
        group.addView(paper)
        group.addView(demo)
        group.check(if (p.mode == "demo") 102 else 101)
        box.addView(group)
        val key = field(box, "Demo API key", p.apiKey)
        val secret = field(box, "Demo API secret", p.apiSecret, password = true)
        val notional = field(box, "Najviše USDT po tradeu", p.maxNotional.toString(), number = true)
        val tg = field(box, "Telegram bot token (neobavezno)", p.tgToken, password = true)
        val chat = field(box, "Telegram chat id (neobavezno)", p.tgChat)
        val err = TextView(this).apply { setTextColor(Color.parseColor("#B4364A")); setPadding(0, dp(10), 0, 0) }
        box.addView(err)
        box.addView(Button(this).apply {
            text = "Spremi i pokreni bota"
            setOnClickListener {
                val mode = if (group.checkedRadioButtonId == 102) "demo" else "paper"
                val n = notional.text.toString().replace(',', '.').toFloatOrNull()
                when {
                    mode == "demo" && (key.text.isBlank() || secret.text.isBlank()) ->
                        err.text = "Za demo mod upiši API key i secret iz Binance Demo Tradinga."
                    n == null || n <= 0f -> err.text = "Iznos po tradeu mora biti broj veći od 0."
                    else -> {
                        p.mode = mode
                        p.apiKey = key.text.toString().trim()
                        p.apiSecret = secret.text.toString().trim()
                        p.maxNotional = n
                        p.tgToken = tg.text.toString().trim()
                        p.tgChat = chat.text.toString().trim()
                        p.configured = true
                        startBotAndShow(true)
                    }
                }
            }
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(16) })
        setContentView(ScrollView(this).apply { addView(box) })
        title = "Regime Bot — postavke"
    }

    private fun startBotAndShow(restart: Boolean) {
        BotService.url = if (restart) "" else BotService.url
        val intent = Intent(this, BotService::class.java).putExtra(BotService.EXTRA_RESTART, restart)
        startForegroundService(intent)
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val st = TextView(this).apply {
            text = "Pokrećem bota…"
            gravity = Gravity.CENTER
            setPadding(dp(16), dp(10), dp(16), dp(10))
        }
        val wv = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            webChromeClient = WebChromeClient()
            webViewClient = object : WebViewClient() {
                override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                    if (request.isForMainFrame) {
                        loadedUrl = ""          // server još nije gore — pokušaj ponovno
                    }
                }
            }
        }
        root.addView(st, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(wv, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        setContentView(root)
        title = "Regime Bot"
        web = wv
        status = st
        loadedUrl = ""
        handler.removeCallbacksAndMessages(null)
        handler.post(object : Runnable {
            override fun run() {
                val u = BotService.url
                when {
                    BotService.error.isNotEmpty() -> st.text = "Greška: ${BotService.error}"
                    u.isNotEmpty() && u != loadedUrl -> {
                        loadedUrl = u
                        st.visibility = android.view.View.GONE
                        wv.loadUrl(u)
                    }
                }
                if (web === wv) handler.postDelayed(this, if (loadedUrl.isEmpty()) 700L else 3000L)
            }
        })
    }

    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menu.add(0, 1, 0, "Osvježi")
        menu.add(0, 2, 1, "Postavke")
        menu.add(0, 3, 2, "Zaustavi bota")
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        when (item.itemId) {
            1 -> web?.reload()
            2 -> showSetup()
            3 -> AlertDialog.Builder(this)
                .setMessage("Zaustaviti bota? Na demo računu stopovi ostaju na burzi.")
                .setPositiveButton("Zaustavi") { _, _ ->
                    startService(Intent(this, BotService::class.java).setAction(BotService.ACTION_STOP))
                    finish()
                }
                .setNegativeButton("Odustani", null)
                .show()
        }
        return true
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        super.onDestroy()
    }
}
