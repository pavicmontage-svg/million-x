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
import java.io.File

/**
 * Runs one Python job (integration test, preflight, ...) in a foreground service so it
 * survives the screen turning off. The order test always ends with its cleanup step.
 */
class JobService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val job = intent?.getStringExtra(EXTRA_JOB) ?: return START_NOT_STICKY
        val args = intent.getStringExtra(EXTRA_ARGS) ?: "{}"
        startForeground(NOTIF_ID, notification("Radi: ${label(job)}"), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        val wl = (getSystemService(Context.POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mxbot:job").apply { acquire(30 * 60 * 1000L) }
        Thread {
            val result = try {
                runJob(this, job, args)
            } catch (e: Throwable) {
                """{"ok": false, "error": ${org.json.JSONObject.quote(e.toString())}}"""
            }
            JobState.finish(job, result)
            if (wl.isHeld) wl.release()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf(startId)
        }.start()
        return START_NOT_STICKY
    }

    private fun notification(text: String): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("MILLION-X Bot")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
    }

    companion object {
        const val CHANNEL = "mxbot_jobs"
        const val NOTIF_ID = 42
        const val EXTRA_JOB = "job"
        const val EXTRA_ARGS = "args"

        fun label(job: String) = when (job) {
            "integration" -> "integracijski test"
            "preflight" -> "provjera računa"
            "selftest" -> "provjera okruženja"
            "telegram_test" -> "Telegram"
            "download_sample" -> "preuzimanje podataka"
            else -> job
        }

        fun start(ctx: Context, job: String, args: String = "{}"): Boolean {
            if (!JobState.tryStart(job)) return false
            ctx.startForegroundService(
                Intent(ctx, JobService::class.java).putExtra(EXTRA_JOB, job).putExtra(EXTRA_ARGS, args)
            )
            return true
        }

        fun requestCancel(ctx: Context) {
            File(ctx.filesDir, "cancel.flag").writeText("cancel")
        }

        fun logFile(ctx: Context) = File(ctx.filesDir, "logs/job.log")

        fun runJob(ctx: Context, job: String, args: String): String {
            val py = Python.getInstance().getModule("mxbot.android_entry")
            return py.callAttr("run_job", job, args, SecureStore(ctx).secretsJson(), ctx.filesDir.absolutePath)
                .toString()
        }
    }
}
