package com.minialexa.link

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import androidx.core.content.ContextCompat
import com.minialexa.MainActivity
import com.minialexa.bridge.AlexaRuntime

class LinkForegroundService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val runtime = AlexaRuntime.get(this)
        if (intent?.action == PAUSE) runtime.pauseDeviceLink(true)
        if (!runtime.link.hasPeers() || runtime.link.isPaused() || intent?.action == PAUSE) {
            stopSelf()
            return START_NOT_STICKY
        }
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, "Kestrel Link", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java).putExtra(MainActivity.OPEN_SETUP, true),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val pause = PendingIntent.getService(this, 1, Intent(this, LinkForegroundService::class.java).setAction(PAUSE),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notification = Notification.Builder(this, CHANNEL)
            .setContentTitle("Kestrel Link")
            .setContentText("Connected-device link is enabled")
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setOngoing(true)
            .setContentIntent(open)
            .addAction(Notification.Action.Builder(null, "Pause link", pause).build())
            .build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(NOTIFICATION, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        else startForeground(NOTIFICATION, notification)
        runtime.link.start()
        return START_STICKY
    }

    override fun onDestroy() {
        AlexaRuntime.get(this).link.stop()
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "kestrel-link"
        private const val PAUSE = "com.minialexa.link.PAUSE"
        private const val NOTIFICATION = 5623

        fun ensureRunning(context: Context) {
            if (Build.VERSION.SDK_INT < 29) return
            val link = AlexaRuntime.get(context).link
            if (link.hasPeers() && !link.isPaused()) runCatching {
                ContextCompat.startForegroundService(context, Intent(context, LinkForegroundService::class.java))
            }
        }
    }
}

class LinkBootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) LinkForegroundService.ensureRunning(context)
    }
}

class LinkTileService : TileService() {
    override fun onStartListening() {
        super.onStartListening()
        updateTile()
    }

    override fun onClick() {
        super.onClick()
        val runtime = AlexaRuntime.get(this)
        if (runtime.link.hasPeers()) runtime.pauseDeviceLink(!runtime.link.isPaused())
        if (!runtime.link.hasPeers() || !runtime.link.isPaused()) {
            val intent = Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(MainActivity.OPEN_SETUP, true)
            if (Build.VERSION.SDK_INT >= 34) {
                startActivityAndCollapse(PendingIntent.getActivity(this, 0, intent,
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
            } else {
                @Suppress("DEPRECATION")
                startActivityAndCollapse(intent)
            }
        }
        updateTile()
    }

    private fun updateTile() {
        val link = AlexaRuntime.get(this).link
        qsTile?.apply {
            state = if (link.hasPeers() && !link.isPaused()) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
            label = "Kestrel Link"
            updateTile()
        }
    }
}
