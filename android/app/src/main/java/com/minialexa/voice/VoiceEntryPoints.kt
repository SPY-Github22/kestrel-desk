package com.minialexa.voice

import android.Manifest
import android.app.Activity
import android.app.KeyguardManager
import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import androidx.core.content.ContextCompat
import com.minialexa.MainActivity
import com.minialexa.bridge.AlexaRuntime

private fun Context.hasMicrophone() =
    ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

private fun Context.voiceIntent() = Intent(this, AlexaForegroundService::class.java)

class AlexaTileService : TileService() {
    override fun onStartListening() {
        super.onStartListening()
        val active = AlexaForegroundService.isRunning
        qsTile?.apply {
            state = if (active) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
            if (Build.VERSION.SDK_INT >= 29) subtitle = if (active) "Voice on" else "Voice off"
            updateTile()
        }
    }

    override fun onClick() {
        super.onClick()
        if (AlexaForegroundService.isRunning) {
            stopService(voiceIntent())
            return
        }
        if (isLocked) {
            unlockAndRun { startVoice() }
        } else {
            startVoice()
        }
    }

    private fun startVoice() {
        if (!hasMicrophone()) {
            collapseInto(Intent(this, MainActivity::class.java).putExtra(MainActivity.OPEN_SETUP, true))
            return
        }
        val start = voiceIntent().setAction(AlexaForegroundService.TILE_START)
        if (AlexaForegroundService.tileNeedsActivity || runCatching { ContextCompat.startForegroundService(this, start) }.isFailure) {
            collapseInto(Intent(this, VoiceShortcutActivity::class.java).setAction(VoiceShortcutActivity.START))
        }
    }

    @Suppress("DEPRECATION")
    private fun collapseInto(intent: Intent) {
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (Build.VERSION.SDK_INT >= 34) {
            startActivityAndCollapse(PendingIntent.getActivity(this, 22, intent, PendingIntent.FLAG_IMMUTABLE))
        } else {
            startActivityAndCollapse(intent)
        }
    }

    companion object {
        fun refresh(context: Context) = requestListeningState(context, ComponentName(context, AlexaTileService::class.java))
    }
}

/** A visible entry point for the launcher shortcut and microphone-start fallback. */
class VoiceShortcutActivity : Activity() {
    private var handled = false

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus || handled) return
        handled = true
        val action = intent.action
        if (action == TOGGLE || action == START) {
            if (action == TOGGLE && AlexaForegroundService.isRunning) {
                stopService(voiceIntent())
            } else if (getSystemService(KeyguardManager::class.java).isDeviceLocked) {
                finish()
                return
            } else if (!hasMicrophone()) {
                startActivity(Intent(this, MainActivity::class.java).putExtra(MainActivity.OPEN_SETUP, true))
            } else {
                if (runCatching { ContextCompat.startForegroundService(this, voiceIntent()) }.isSuccess) {
                    window.decorView.postDelayed({ if (!isFinishing) finish() }, 750)
                    return
                }
                AlexaRuntime.get(this).status("Android could not start the microphone from the shortcut.")
                startActivity(Intent(this, MainActivity::class.java).putExtra(MainActivity.OPEN_SETUP, true))
            }
        }
        finish()
    }

    companion object {
        const val TOGGLE = "com.minialexa.TOGGLE_VOICE"
        const val START = "com.minialexa.START_VOICE"
    }
}
