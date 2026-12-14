package com.minialexa.system

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import org.json.JSONObject
import java.util.UUID

class AndroidTimers(private val context: Context) {
    private val manager = context.getSystemService(AlarmManager::class.java)
    private val prefs = context.getSharedPreferences("mini-alexa-timers", Context.MODE_PRIVATE)
    private data class Entry(val label: String, val deadline: Long)

    private fun entries(): Map<String, Entry> = prefs.all.mapNotNull { (id, value) ->
        runCatching {
            val data = JSONObject(value as String)
            id to Entry(data.getString("label"), data.getLong("deadline"))
        }.getOrNull()
    }.toMap()

    private fun pending(id: String) = PendingIntent.getBroadcast(
        context, 0, Intent(context, TimerReceiver::class.java).setData(Uri.fromParts("minialexa-timer", id, null)),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    private fun exact() = Build.VERSION.SDK_INT < 31 || manager.canScheduleExactAlarms()

    private fun schedule(id: String, deadline: Long) {
        val alarm = pending(id)
        if (exact()) {
            runCatching { manager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, deadline, alarm) }
                .onFailure { manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, deadline, alarm) }
        } else {
            manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, deadline, alarm)
        }
    }

    fun set(seconds: Int, label: String): Pair<Boolean, String> = synchronized(guard) {
        if (seconds !in 1..86400) return false to "Specify a timer from one second to 24 hours."
        val id = UUID.randomUUID().toString()
        val deadline = System.currentTimeMillis() + seconds * 1000L
        val name = label.ifBlank { "Mini Alexa timer" }.take(90)
        val entry = JSONObject().put("label", name).put("deadline", deadline)
        if (!prefs.edit().putString(id, entry.toString()).commit()) return false to "Could not store the timer."
        try {
            schedule(id, deadline)
        } catch (_: Exception) {
            prefs.edit().remove(id).commit()
            return false to "Android could not schedule the timer."
        }
        val timing = if (exact()) "" else " Android may delay it when the device sleeps."
        true to "Set $name for $seconds seconds.$timing"
    }

    fun status(): Pair<Boolean, String> = synchronized(guard) {
        val now = System.currentTimeMillis()
        val names = entries().values.sortedBy { it.deadline }.take(5).joinToString(", ") {
            "${it.label} has ${(it.deadline - now).coerceAtLeast(0) / 1000} seconds left"
        }
        true to if (names.isBlank()) "No Mini Alexa timers are active." else "$names."
    }

    fun cancelAll(): Pair<Boolean, String> = synchronized(guard) {
        val existing = entries()
        for (id in existing.keys) manager.cancel(pending(id))
        val ok = prefs.edit().clear().commit()
        ok to if (ok) "Cancelled ${existing.size} Mini Alexa timers." else "Could not update saved timers."
    }

    fun restore() = synchronized(guard) {
        entries().forEach { (id, entry) -> schedule(id, maxOf(System.currentTimeMillis(), entry.deadline)) }
    }

    fun expire(id: String): Unit = synchronized(guard) {
        val entry = entries()[id] ?: return
        prefs.edit().remove(id).commit()
        val notifications = context.getSystemService(NotificationManager::class.java)
        notifications.createNotificationChannel(NotificationChannel("timers", "Timers", NotificationManager.IMPORTANCE_HIGH))
        runCatching {
            notifications.notify(id.hashCode(), NotificationCompat.Builder(context, "timers")
                .setSmallIcon(android.R.drawable.ic_lock_idle_alarm).setContentTitle(entry.label)
                .setContentText("Timer finished.").setAutoCancel(true).build())
        }
        Unit
    }

    companion object { private val guard = Any() }
}

class TimerReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val timers = AndroidTimers(context)
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) timers.restore()
        else intent.data?.schemeSpecificPart?.let(timers::expire)
    }
}
