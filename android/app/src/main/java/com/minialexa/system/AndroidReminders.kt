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
import androidx.core.app.NotificationManagerCompat
import com.minialexa.bridge.AlexaRuntime
import org.json.JSONArray

class AndroidReminders(private val context: Context) {
    private val alarms = context.getSystemService(AlarmManager::class.java)

    private fun pending(id: Long) = PendingIntent.getBroadcast(
        context, 0, Intent(context, ReminderReceiver::class.java).setData(Uri.fromParts("minialexa-reminder", id.toString(), null)),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    fun schedule(id: Long, dueMs: Long): Pair<Boolean, String> = runCatching {
        require(id > 0 && dueMs > 0)
        val alarm = pending(id)
        val notifications = NotificationManagerCompat.from(context)
        val delivery = if (notifications.areNotificationsEnabled()) "" else "Enable Mini Alexa notifications to see reminder alerts."
        if (Build.VERSION.SDK_INT < 31 || alarms.canScheduleExactAlarms()) {
            try {
                alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, dueMs, alarm)
                return true to delivery
            } catch (_: SecurityException) {
                // Exact-alarm permission may be revoked between the check and call.
            }
        }
        alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, dueMs, alarm)
        true to listOf("Android may delay delivery while the phone sleeps.", delivery).filter(String::isNotEmpty).joinToString(" ")
    }.getOrElse { false to "Android could not schedule the reminder." }

    fun cancel(id: Long) { alarms.cancel(pending(id)) }

    fun restore(entries: JSONArray) {
        for (index in 0 until entries.length()) {
            val entry = entries.getJSONObject(index)
            schedule(entry.getLong("id"), entry.getLong("due_ms"))
        }
    }

    fun notifyDue(runtime: AlexaRuntime, due: JSONArray, missed: Boolean) {
        if (due.length() == 0) return
        val labels = List(due.length()) { due.getJSONObject(it).getString("label") }
        val notification = formatReminderNotification(labels, missed)
        val notifications = context.getSystemService(NotificationManager::class.java)
        notifications.createNotificationChannel(NotificationChannel(CHANNEL, "Reminders", NotificationManager.IMPORTANCE_HIGH))
        runCatching {
            val dashboard = PendingIntent.getActivity(context, 29, runtime.dashboardIntent(), PendingIntent.FLAG_IMMUTABLE)
            notifications.notify(due.getJSONObject(0).getLong("id").hashCode() xor 0x5a11,
                NotificationCompat.Builder(context, CHANNEL)
                    .setSmallIcon(android.R.drawable.ic_lock_idle_alarm).setContentTitle(notification.title)
                    .setContentText(labels.first()).setStyle(NotificationCompat.BigTextStyle().bigText(notification.body))
                    .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
                    .setContentIntent(dashboard).setAutoCancel(true).build())
        }
        runtime.announceReminder(notification.speech)
    }

    companion object { private const val CHANNEL = "reminders" }
}

internal data class ReminderNotification(val title: String, val body: String, val speech: String)

internal fun formatReminderNotification(labels: List<String>, missed: Boolean): ReminderNotification {
    val title = if (missed) "Missed reminders" else if (labels.size == 1) "Reminder" else "Reminders"
    val speech = labels.joinToString(" ") { label ->
        if (label.lastOrNull() in listOf('.', '!', '?')) label else "$label."
    }
    return ReminderNotification(title, labels.joinToString("\n"), "$title. $speech")
}

class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val event = when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED -> "boot"
            Intent.ACTION_TIME_CHANGED, AlarmManager.ACTION_SCHEDULE_EXACT_ALARM_PERMISSION_STATE_CHANGED -> "restore"
            else -> if (intent.data?.scheme == "minialexa-reminder") "alarm" else return
        }
        val pending = goAsync()
        AlexaRuntime.get(context).reminderEvent(event) { pending.finish() }
    }
}
