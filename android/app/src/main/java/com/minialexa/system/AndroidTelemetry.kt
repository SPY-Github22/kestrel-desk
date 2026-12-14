package com.minialexa.system

import android.app.ActivityManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.StatFs
import android.os.SystemClock
import androidx.core.app.NotificationCompat

/** Low-overhead memory and storage alerts while the microphone service runs. */
class AndroidTelemetry(private val context: Context) {
    private val handler = Handler(Looper.getMainLooper())
    private val check = Runnable { sample() }
    private var lastNotice = 0L

    fun start() {
        handler.removeCallbacks(check)
        handler.postDelayed(check, 60_000)
    }

    fun stop() { handler.removeCallbacks(check) }

    private fun sample() {
        try {
            val memory = ActivityManager.MemoryInfo()
            context.getSystemService(ActivityManager::class.java).getMemoryInfo(memory)
            val storage = StatFs(context.filesDir.absolutePath)
            val scarce = storage.totalBytes > 0 && storage.availableBytes < storage.totalBytes / 20
            val now = SystemClock.elapsedRealtime()
            if ((memory.lowMemory || scarce) && (lastNotice == 0L || now - lastNotice > 15 * 60_000L)) {
                val notices = context.getSystemService(NotificationManager::class.java)
                notices.createNotificationChannel(NotificationChannel("telemetry", "System alerts", NotificationManager.IMPORTANCE_LOW))
                notices.notify(81, NotificationCompat.Builder(context, "telemetry")
                    .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("Mini Alexa system alert")
                    .setContentText(if (memory.lowMemory) "Android reports low available memory." else "Internal storage is nearly full.")
                    .setAutoCancel(true).build())
                lastNotice = now
            }
        } catch (_: Exception) {
            // Permission or device reporting can be unavailable. Wake capture continues.
        }
        handler.postDelayed(check, 60_000)
    }
}
