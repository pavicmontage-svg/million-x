package com.millionx.regime

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.util.concurrent.Executors

/** Pozadinski servis u kojem radi Python bot (i lokalni dashboard na 127.0.0.1:8787). */
class BotService : Service() {

    companion object {
        const val CHANNEL = "regime_bot"
        const val ACTION_STOP = "com.millionx.regime.STOP"
        const val EXTRA_RESTART = "restart"
        @Volatile var url: String = ""
        @Volatile var error: String = ""
        @Volatile var running: Boolean = false
    }

    private val worker = Executors.newSingleThreadExecutor()
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, "Regime Bot", NotificationManager.IMPORTANCE_LOW)
        )
    }

    private fun notification(text: String): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_menu_compass)
            .setContentTitle("Regime Bot")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            worker.execute {
                runCatching { python().getModule("regime_bot.android_entry").callAttr("stop") }
                url = ""
                running = false
            }
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        val prefs = Prefs(this)
        val n = notification("Radi u modu ${prefs.mode.uppercase()}")
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(1, n)
        }
        if (wakeLock == null) {
            val pm = getSystemService(PowerManager::class.java)
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "RegimeBot::engine").also {
                it.setReferenceCounted(false)
                it.acquire()
            }
        }
        val restart = intent?.getBooleanExtra(EXTRA_RESTART, false) ?: false
        worker.execute {
            try {
                val mod = python().getModule("regime_bot.android_entry")
                if (restart) mod.callAttr("stop")
                url = mod.callAttr(
                    "start", filesDir.absolutePath, prefs.mode, prefs.apiKey, prefs.apiSecret,
                    prefs.tgToken, prefs.tgChat, prefs.maxNotional.toDouble()
                ).toString()
                error = ""
                running = true
            } catch (e: Throwable) {
                error = e.message ?: e.toString()
                running = false
            }
        }
        return START_STICKY
    }

    private fun python(): Python {
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        return Python.getInstance()
    }

    override fun onDestroy() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        super.onDestroy()
    }
}
