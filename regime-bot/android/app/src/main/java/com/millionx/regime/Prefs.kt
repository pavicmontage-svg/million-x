package com.millionx.regime

import android.content.Context

/** Postavke bota. Spremljene su u privatnu pohranu aplikacije (drugim aplikacijama nedostupno). */
class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("regime_bot", Context.MODE_PRIVATE)

    var configured: Boolean
        get() = sp.getBoolean("configured", false)
        set(v) = sp.edit().putBoolean("configured", v).apply()
    var mode: String
        get() = sp.getString("mode", "paper") ?: "paper"
        set(v) = sp.edit().putString("mode", v).apply()
    var apiKey: String
        get() = sp.getString("api_key", "") ?: ""
        set(v) = sp.edit().putString("api_key", v).apply()
    var apiSecret: String
        get() = sp.getString("api_secret", "") ?: ""
        set(v) = sp.edit().putString("api_secret", v).apply()
    var tgToken: String
        get() = sp.getString("tg_token", "") ?: ""
        set(v) = sp.edit().putString("tg_token", v).apply()
    var tgChat: String
        get() = sp.getString("tg_chat", "") ?: ""
        set(v) = sp.edit().putString("tg_chat", v).apply()
    var maxNotional: Float
        get() = sp.getFloat("max_notional", 15f)
        set(v) = sp.edit().putFloat("max_notional", v).apply()
}
