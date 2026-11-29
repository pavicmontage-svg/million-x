package com.millionx.bot

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * API keys and the Telegram token, encrypted with an AES-256-GCM key that never leaves the
 * Android Keystore. Values are handed to the embedded Python only in memory (never written
 * to files) and are excluded from backups (data_extraction_rules.xml).
 */
class SecureStore(context: Context) {
    private val prefs = context.getSharedPreferences("mxbot_secure", Context.MODE_PRIVATE)
    private val alias = "mxbot_master_key"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getEntry(alias, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(
            KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return gen.generateKey()
    }

    fun put(name: String, value: String?) {
        val v = value?.trim()
        if (v.isNullOrEmpty()) { prefs.edit().remove(name).apply(); return }
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.ENCRYPT_MODE, key())
        val enc = c.doFinal(v.toByteArray(Charsets.UTF_8))
        val blob = Base64.encodeToString(c.iv, Base64.NO_WRAP) + ":" + Base64.encodeToString(enc, Base64.NO_WRAP)
        prefs.edit().putString(name, blob).apply()
    }

    fun get(name: String): String {
        val blob = prefs.getString(name, null) ?: return ""
        return try {
            val parts = blob.split(":")
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)))
            String(c.doFinal(Base64.decode(parts[1], Base64.NO_WRAP)), Charsets.UTF_8)
        } catch (e: Exception) {
            ""
        }
    }

    fun has(name: String) = prefs.contains(name)

    /** Same names as the bot's .env, so the Python side reads them unchanged.
     *  Note: built without `apply {}` - inside it `get(n)` would resolve to JSONObject.get(),
     *  which throws for a missing key (bug in v0.3.0). */
    fun secretsJson(): String {
        val out = JSONObject()
        for (n in NAMES) out.put(n, this.get(n))
        return out.toString()
    }

    companion object {
        const val DEMO_KEY = "BINANCE_DEMO_API_KEY"
        const val DEMO_SECRET = "BINANCE_DEMO_API_SECRET"
        const val SPOT_KEY = "BINANCE_DEMO_SPOT_API_KEY"
        const val SPOT_SECRET = "BINANCE_DEMO_SPOT_API_SECRET"
        const val TG_TOKEN = "TELEGRAM_BOT_TOKEN"
        const val TG_CHAT = "TELEGRAM_CHAT_ID"
        val NAMES = listOf(DEMO_KEY, DEMO_SECRET, SPOT_KEY, SPOT_SECRET, TG_TOKEN, TG_CHAT)
    }
}
