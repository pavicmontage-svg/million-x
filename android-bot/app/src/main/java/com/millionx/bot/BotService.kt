package com.millionx.bot

import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import com.chaquo.python.Python
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * Runs the Python trading bot (mxbot.android_entry.run_bot) in a foreground service.
 * START_STICKY: if Android kills the process, the service is restarted in the last mode.
 */
class BotService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val prefs = getSharedPreferences("mxbot_bot", MODE_PRIVATE)
        val mode = intent?.getStringExtra(EXTRA_MODE) ?: prefs.getString("mode", null) ?: return START_NOT_STICKY
        if (running.value != null) return START_STICKY
        prefs.edit().putString("mode", mode).putBoolean("want_running", true).apply()
        val fgsType = if (android.os.Build.VERSION.SDK_INT >= 34) ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
                      else ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        startForeground(NOTIF_ID, notification("Bot radi: ${label(mode)}"), fgsType)
        _running.value = mode
        val wl = (getSystemService(Context.POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mxbot:bot").apply { acquire() }
        Thread {
            val result = try {
                Python.getInstance().getModule("mxbot.android_entry")
                    .callAttr("run_bot", mode, SecureStore(this).secretsJson(), filesDir.absolutePath).toString()
            } catch (e: Throwable) {
                """{"ok": false, "error": ${org.json.JSONObject.quote(e.toString())}}"""
            }
            _lastResult.value = result
            _running.value = null
            if (wl.isHeld) wl.release()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        }.start()
        return START_STICKY
    }

    private fun notification(text: String): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, JobService.CHANNEL)
            .setSmallIcon(R.drawable.ic_stat).setContentTitle("MILLION-X Bot").setContentText(text)
            .setContentIntent(open).setOngoing(true).build()
    }

    companion object {
        const val EXTRA_MODE = "mode"
        const val NOTIF_ID = 43
        private val _running = MutableStateFlow<String?>(null)
        val running: StateFlow<String?> = _running
        private val _lastResult = MutableStateFlow<String?>(null)
        val lastResult: StateFlow<String?> = _lastResult

        fun label(mode: String) = if (mode == "demo") "DEMO (Binance Demo Trading)" else "PAPER (bez naloga)"

        fun start(ctx: Context, mode: String) {
            ctx.startForegroundService(Intent(ctx, BotService::class.java).putExtra(EXTRA_MODE, mode))
        }

        fun stop(ctx: Context) {
            val mode = running.value ?: return
            ctx.getSharedPreferences("mxbot_bot", MODE_PRIVATE).edit().putBoolean("want_running", false).apply()
            Thread {
                Python.getInstance().getModule("mxbot.android_entry").callAttr("request_stop", mode, ctx.filesDir.absolutePath)
            }.start()
        }
    }
}
